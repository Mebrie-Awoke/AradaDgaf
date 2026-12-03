import hashlib
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from bson import ObjectId
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.http import FileResponse
from pymongo import DESCENDING, ReturnDocument
from pymongo.errors import PyMongoError
from rest_framework import status
from rest_framework.exceptions import APIException, AuthenticationFailed, NotFound, PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .db import get_database
from .pagination import paginate_mongo
from .permissions import IsAdmin, can_access_ticket
from .serializers import (
    AdminProfileUpdateSerializer, AdminPasswordChangeSerializer,
    AttachmentMetadataSerializer, CommentSerializer, LoginSerializer,
    NamedResourceSerializer, ProvisionUserSerializer, RegistrationSerializer,
    TicketCreateSerializer, TicketUpdateSerializer, UserUpdateSerializer,
    NamedResourceUpdateSerializer, RegistrationApprovalSerializer,
    RegistrationRejectionSerializer,
)
from .utils import json_safe, public_user


logger = logging.getLogger(__name__)


class AttachmentStorageUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "Attachment storage is temporarily unavailable."
    default_code = "storage_unavailable"


def now():
    return datetime.now(timezone.utc)


def success(data, http_status=status.HTTP_200_OK):
    return Response({"success": True, "data": json_safe(data)}, status=http_status)


def parse_object_id(value, field="id"):
    if not ObjectId.is_valid(str(value)):
        raise ValidationError({field: "A valid identifier is required."})
    return ObjectId(str(value))


def require_reference(database, collection, value, field):
    if not value:
        return None
    reference_id = parse_object_id(value, field)
    if not database[collection].find_one({"_id": reference_id, "is_active": {"$ne": False}}):
        raise ValidationError({field: "The selected record does not exist."})
    return reference_id


def insert_audit(database, ticket, actor, action, changes=None):
    database.ticket_audit.insert_one({
        "ticket_id": ticket["_id"], "ticket_number": ticket["number"],
        "actor_id": ObjectId(actor.id), "actor_name": actor.name or actor.email,
        "action": action, "changes": changes or {}, "created_at": now(),
    })


def notify(database, user_id, kind, message, ticket):
    if user_id:
        database.notifications.insert_one({
            "user_id": ObjectId(str(user_id)), "kind": kind, "message": message,
            "ticket_id": ticket["_id"], "ticket_number": ticket["number"],
            "created_at": now(), "read": False,
        })


def get_ticket(database, ticket_id):
    ticket = database.tickets.find_one({"_id": parse_object_id(ticket_id, "ticket_id")})
    if not ticket:
        raise NotFound("Ticket not found.")
    return ticket


def check_ticket_access(user, ticket):
    if not can_access_ticket(user, ticket):
        raise NotFound("Ticket not found.")


def private_attachment_storage():
    try:
        return storages["private_attachments"]
    except Exception as exc:
        logger.exception("Could not initialize private attachment storage")
        raise AttachmentStorageUnavailable() from exc


def public_attachment(document):
    result = json_safe(document)
    result.pop("storage_key", None)
    return result


def valid_attachment_content(content_type, data):
    if content_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
    if content_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n") and b"IEND" in data[-16:]
    return False


def validate_storage_key(storage_key, ticket_id):
    if not isinstance(storage_key, str):
        return False
    prefix = f"{ticket_id}/"
    if not storage_key.startswith(prefix):
        return False
    filename = storage_key[len(prefix):]
    return re.fullmatch(r"[0-9a-f]{32}\.(?:jpg|jpeg|png)", filename) is not None


def cleanup_failed_attachment(database, storage, storage_key):
    try:
        database.attachments.delete_one({"storage_key": storage_key})
    except PyMongoError:
        logger.exception("Could not roll back attachment metadata for storage key %s", storage_key)
    try:
        storage.delete(storage_key)
    except Exception:
        logger.exception("Could not remove failed attachment file with storage key %s", storage_key)


class HealthCheckView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        return Response({
            "success": True,
            "message": "AradaDgaf API is running successfully.",
            "service": "AradaDgaf Backend",
        }, status=status.HTTP_200_OK)


class RegistrationView(APIView):
    # Public self-registration is intentionally disabled. Staff accounts are
    # provisioned only by an authenticated administrator through /v1/users/.
    permission_classes = [IsAdmin]

    def post(self, request):
        serializer = RegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        database = get_database()
        values = serializer.validated_data
        department_id = require_reference(database, "departments", values.get("department_id"), "department_id")
        username = values.get("username")
        if username and database.users.find_one({"username": username}):
            raise ValidationError({"username": "This username is already in use."})
        user = {
            "email": values["email"], "name": values["name"],
            **({"username": username} if username else {}),
            "phone_number": values.get("phone_number", ""),
            "office_location": values.get("office_location", ""),
            "password": make_password(values["password"]), "role": "employee",
            "department_id": department_id, "is_active": True,
            "created_at": now(), "updated_at": now(),
        }
        inserted = database.users.insert_one(user)
        user["_id"] = inserted.inserted_id
        return success({"user": public_user(user)}, status.HTTP_201_CREATED)


class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        database = get_database()
        values = serializer.validated_data
        login_id = (values.get("email") or values.get("username") or "").strip().lower()
        user = database.users.find_one({"$or": [{"email": login_id}, {"username": login_id}]})
        if not user or not user.get("password") or not check_password(values["password"], user["password"]):
            raise AuthenticationFailed("Invalid email or password.")

        account_status = user.get("status")
        if not account_status:
            account_status = "active" if user.get("is_active", True) else "suspended"

        if account_status == "pending":
            return Response({
                "success": False,
                "error": "account_pending",
                "code": "account_pending",
                "message": "Account registration is pending administrator approval.",
            }, status=status.HTTP_403_FORBIDDEN)
        if account_status == "rejected":
            return Response({
                "success": False,
                "error": "account_rejected",
                "code": "account_rejected",
                "message": f"Account was not approved: {user.get('rejection_reason', '')}",
                "reason": user.get("rejection_reason", ""),
            }, status=status.HTTP_403_FORBIDDEN)
        if account_status == "suspended" or not user.get("is_active", True):
            return Response({
                "success": False,
                "error": "account_suspended",
                "code": "account_suspended",
                "message": "This account is suspended.",
            }, status=status.HTTP_403_FORBIDDEN)
        token = secrets.token_urlsafe(40)
        expires_at = now() + timedelta(seconds=settings.ACCESS_TOKEN_TTL_SECONDS)
        database.access_tokens.insert_one({
            "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "user_id": user["_id"], "expires_at": expires_at, "created_at": now(),
        })
        return success({"access_token": token, "token_type": "Bearer", "expires_at": expires_at, "user": public_user(user)})


class LogoutView(APIView):
    def post(self, request):
        get_database().access_tokens.delete_one({"_id": request.auth["_id"]})
        return success({"message": "Logged out."})


class AdminProfileView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        database = get_database()
        user = database.users.find_one({"_id": ObjectId(request.user.id)})
        if not user:
            raise NotFound("Administrator account not found.")
        return success({"user": public_user(user)})

    def patch(self, request):
        serializer = AdminProfileUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        database = get_database()
        user_id = ObjectId(request.user.id)
        current = database.users.find_one({"_id": user_id})
        if not current:
            raise NotFound("Administrator account not found.")
        updates = serializer.validated_data
        if "email" in updates and database.users.find_one({
            "email": updates["email"], "_id": {"$ne": user_id},
        }):
            raise ValidationError({"email": "This email address is already in use."})
        changes = {
            key: {"from": current.get(key, ""), "to": value}
            for key, value in updates.items() if current.get(key, "") != value
        }
        if not changes:
            return success({"user": public_user(current)})
        updates["updated_at"] = now()
        updated = database.users.find_one_and_update(
            {"_id": user_id}, {"$set": updates}, return_document=ReturnDocument.AFTER,
        )
        database.admin_audit.insert_one({
            "actor_id": user_id, "actor_email": updated.get("email"),
            "action": "admin_profile_updated", "changes": changes, "created_at": now(),
        })
        return success({"user": public_user(updated)})

    def post(self, request):
        serializer = AdminPasswordChangeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        database = get_database()
        user_id = ObjectId(request.user.id)
        user = database.users.find_one({"_id": user_id})
        if not user or not check_password(values["current_password"], user.get("password", "")):
            raise ValidationError({"current_password": "Current password is incorrect."})
        database.users.update_one(
            {"_id": user_id},
            {"$set": {"password": make_password(values["new_password"]), "updated_at": now()}},
        )
        database.admin_audit.insert_one({
            "actor_id": user_id, "actor_email": user.get("email"),
            "action": "admin_password_changed", "created_at": now(),
        })
        return success({"message": "Password changed successfully."})


class UsersView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        query = {}
        role = request.query_params.get("role")
        if role:
            query["role"] = role
        return paginate_mongo(get_database().users, request, query=query, projection={"password": 0}, transform=public_user)

    def post(self, request):
        serializer = ProvisionUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        database = get_database()
        values = serializer.validated_data
        department_id = require_reference(database, "departments", values.get("department_id"), "department_id")
        username = values.get("username")
        if username and database.users.find_one({"username": username}):
            raise ValidationError({"username": "This username is already in use."})
        user = {
            "email": values["email"], "name": values["name"],
            **({"username": username} if username else {}),
            "phone_number": values.get("phone_number", ""),
            "office_location": values.get("office_location", ""),
            "password": make_password(values["password"]), "role": values["role"],
            "department_id": department_id, "is_active": True,
            "created_at": now(), "updated_at": now(),
        }
        inserted = database.users.insert_one(user)
        user["_id"] = inserted.inserted_id
        database.admin_audit.insert_one({
            "actor_id": ObjectId(request.user.id), "actor_email": request.user.email,
            "action": "user_created", "target_user_id": inserted.inserted_id,
            "changes": {"role": values["role"], "email": values["email"]}, "created_at": now(),
        })
        return success({"user": public_user(user)}, status.HTTP_201_CREATED)


class UserDetailView(APIView):
    permission_classes = [IsAdmin]

    def patch(self, request, user_id):
        database = get_database()
        target_id = parse_object_id(user_id, "user_id")
        target = database.users.find_one({"_id": target_id})
        if not target:
            raise NotFound("User not found.")
        serializer = UserUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updates = serializer.validated_data.copy()
        if "department_id" in updates:
            updates["department_id"] = require_reference(
                database, "departments", updates["department_id"], "department_id"
            )
        if target_id == ObjectId(request.user.id) and updates.get("is_active") is False:
            raise ValidationError({"is_active": "You cannot deactivate your own account."})
        loses_admin = target.get("role") == "admin" and (
            updates.get("role", "admin") != "admin" or updates.get("is_active") is False
        )
        if loses_admin and database.users.count_documents({
            "role": "admin", "is_active": {"$ne": False},
        }) <= 1:
            raise ValidationError({"role": "At least one active administrator must remain."})
        changes = {
            key: {"from": str(target.get(key)) if key == "department_id" and target.get(key) else target.get(key),
                  "to": str(value) if key == "department_id" and value else value}
            for key, value in updates.items() if target.get(key) != value
        }
        if not changes:
            return success({"user": public_user(target)})
        updates["updated_at"] = now()
        updated = database.users.find_one_and_update(
            {"_id": target_id}, {"$set": updates}, return_document=ReturnDocument.AFTER,
        )
        database.admin_audit.insert_one({
            "actor_id": ObjectId(request.user.id), "actor_email": request.user.email,
            "action": "user_updated", "target_user_id": target_id,
            "changes": changes, "created_at": now(),
        })
        if target.get("role") == "support" and (
            updates.get("role", "support") != "support" or updates.get("is_active") is False
        ):
            released = database.tickets.find({
                "assigned_to": target_id, "status": {"$in": ["assigned", "in_progress"]},
            })
            for ticket in released:
                insert_audit(database, ticket, request.user, "technician_access_removed", {
                    "assigned_to": str(target_id), "status": "submitted",
                })
            database.tickets.update_many(
                {"assigned_to": target_id, "status": {"$in": ["assigned", "in_progress"]}},
                {"$set": {
                    "assigned_to": None, "assigned_technician": None,
                    "status": "submitted", "mobile_status": "submitted",
                    "started_at": None, "updated_at": now(),
                }, "$inc": {"version": 1}},
            )
            database.tickets.update_many(
                {"assigned_to": target_id, "status": {"$nin": ["assigned", "in_progress"]}},
                {"$set": {
                    "assigned_to": None, "assigned_technician": None, "updated_at": now(),
                }, "$inc": {"version": 1}},
            )
        return success({"user": public_user(updated)})

    def delete(self, request, user_id):
        database = get_database()
        target_id = parse_object_id(user_id, "user_id")
        target = database.users.find_one({"_id": target_id})
        if not target:
            raise NotFound("User not found.")
        if target_id == ObjectId(request.user.id):
            raise ValidationError({"user": "You cannot delete your own administrator account."})
        if target.get("role") == "admin" and database.users.count_documents({
            "role": "admin", "is_active": {"$ne": False},
        }) <= 1:
            raise ValidationError({"user": "At least one active administrator must remain."})

        # Preserve ticket history. If a support person is removed, release their
        # active assignments so tickets return to the administrator's queue.
        if target.get("role") == "support":
            active_tickets = database.tickets.find({
                "assigned_to": target_id, "status": {"$in": ["assigned", "in_progress"]},
            })
            for ticket in active_tickets:
                insert_audit(database, ticket, request.user, "technician_removed",
                             {"assigned_to": str(target_id), "status": "submitted"})
            database.tickets.update_many(
                {"assigned_to": target_id, "status": {"$in": ["assigned", "in_progress"]}},
                {"$set": {
                    "assigned_to": None, "assigned_technician": None,
                    "status": "submitted", "mobile_status": "submitted",
                    "started_at": None, "updated_at": now(),
                }, "$inc": {"version": 1}},
            )
            database.tickets.update_many(
                {"assigned_to": target_id},
                {"$set": {"assigned_to": None, "assigned_technician": None, "updated_at": now()},
                 "$inc": {"version": 1}},
            )

        database.access_tokens.delete_many({"user_id": target_id})
        database.notifications.delete_many({"user_id": target_id})
        database.users.delete_one({"_id": target_id})
        database.admin_audit.insert_one({
            "actor_id": ObjectId(request.user.id), "actor_email": request.user.email,
            "action": "user_deleted", "target_user_id": target_id,
            "changes": {"email": target.get("email"), "role": target.get("role")},
            "created_at": now(),
        })
        return success({"message": "User deleted. Related ticket history was preserved."})


class AdminRegistrationsView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        database = get_database()
        query = {}
        status_param = request.query_params.get("status")
        if status_param:
            query["status"] = status_param
        role_param = request.query_params.get("role")
        if role_param:
            backend_role = "support" if role_param == "technician" else role_param
            query["role"] = backend_role
        search = request.query_params.get("q", "").strip()
        if search:
            safe = re.escape(search[:100])
            query["$or"] = [
                {"name": {"$regex": safe, "$options": "i"}},
                {"username": {"$regex": safe, "$options": "i"}},
                {"employee_id": {"$regex": safe, "$options": "i"}},
                {"registration_reference": {"$regex": safe, "$options": "i"}},
                {"email": {"$regex": safe, "$options": "i"}},
            ]
        return paginate_mongo(database.users, request, query=query, sort=[("created_at", DESCENDING)], transform=public_user)


class AdminRegistrationApproveView(APIView):
    permission_classes = [IsAdmin]

    def post(self, request, user_id):
        database = get_database()
        target_id = parse_object_id(user_id, "user_id")
        target = database.users.find_one({"_id": target_id})
        if not target:
            raise NotFound("Registration not found.")

        serializer = RegistrationApprovalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        updates = {
            "status": "active",
            "is_active": True,
            "approved_at": now(),
            "approved_by": ObjectId(request.user.id),
            "updated_at": now(),
        }
        if "specialties" in serializer.validated_data and serializer.validated_data["specialties"]:
            updates["specialties"] = serializer.validated_data["specialties"]
        if "qualification_note" in serializer.validated_data and serializer.validated_data["qualification_note"]:
            updates["qualification_note"] = serializer.validated_data["qualification_note"]

        updated = database.users.find_one_and_update(
            {"_id": target_id},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )

        database.admin_audit.insert_one({
            "actor_id": ObjectId(request.user.id),
            "actor_email": request.user.email,
            "action": "registration_approved",
            "target_user_id": target_id,
            "target_username": target.get("username"),
            "role": target.get("role"),
            "changes": {"status": {"from": target.get("status"), "to": "active"}},
            "created_at": now(),
        })

        return success({"user": public_user(updated)})


class AdminRegistrationRejectView(APIView):
    permission_classes = [IsAdmin]

    def post(self, request, user_id):
        database = get_database()
        target_id = parse_object_id(user_id, "user_id")
        target = database.users.find_one({"_id": target_id})
        if not target:
            raise NotFound("Registration not found.")

        serializer = RegistrationRejectionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"]

        updates = {
            "status": "rejected",
            "is_active": False,
            "rejection_reason": reason,
            "rejected_at": now(),
            "rejected_by": ObjectId(request.user.id),
            "updated_at": now(),
        }

        updated = database.users.find_one_and_update(
            {"_id": target_id},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )

        database.admin_audit.insert_one({
            "actor_id": ObjectId(request.user.id),
            "actor_email": request.user.email,
            "action": "registration_rejected",
            "target_user_id": target_id,
            "target_username": target.get("username"),
            "role": target.get("role"),
            "reason": reason,
            "changes": {"status": {"from": target.get("status"), "to": "rejected"}},
            "created_at": now(),
        })

        return success({"user": public_user(updated)})



class TicketListCreateView(APIView):
    def get(self, request):
        database = get_database()
        query = {}
        if request.user.role == "employee":
            query["owner_id"] = ObjectId(request.user.id)
        elif request.user.role == "support":
            query["assigned_to"] = ObjectId(request.user.id)
        for field in ("status", "priority"):
            value = request.query_params.get(field)
            allowed = {"submitted", "assigned", "in_progress", "resolved", "closed"} if field == "status" else {"low", "medium", "high", "critical"}
            if value:
                if value not in allowed:
                    raise ValidationError({field: "Invalid filter value."})
                query[field] = value
        for param, field, collection in (
            ("department_id", "department_id", "departments"),
            ("category_id", "category_id", "categories"),
            ("assigned_to", "assigned_to", "users"),
        ):
            if request.query_params.get(param):
                query[field] = require_reference(database, collection, request.query_params[param], param)
        search = request.query_params.get("q", "").strip()
        if search:
            safe = re.escape(search[:100])
            query["$or"] = [
                {"title": {"$regex": safe, "$options": "i"}},
                {"description": {"$regex": safe, "$options": "i"}},
                {"number": {"$regex": safe, "$options": "i"}},
            ]
        return paginate_mongo(database.tickets, request, query=query)

    def post(self, request):
        serializer = TicketCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        database = get_database()
        values = serializer.validated_data
        category_id = require_reference(database, "categories", values.get("category_id"), "category_id")
        department_id = require_reference(
            database, "departments", values.get("department_id") or request.user.department_id, "department_id"
        )
        created = now()
        sequence = database.counters.find_one_and_update(
            {"_id": f"ticket:{created.year}"}, {"$inc": {"sequence": 1}},
            upsert=True, return_document=ReturnDocument.AFTER,
        )
        ticket = {
            "number": f"AF-{created.year}-{sequence['sequence']:05d}",
            "title": values["title"], "description": values["description"],
            "status": "submitted", "priority": values["priority"],
            "owner_id": ObjectId(request.user.id), "owner_name": request.user.name or request.user.email,
            "assigned_to": None, "category_id": category_id, "department_id": department_id,
            "resolution_note": "", "created_at": created, "updated_at": created,
            "resolved_at": None, "closed_at": None, "version": 1,
        }
        inserted = database.tickets.insert_one(ticket)
        ticket["_id"] = inserted.inserted_id
        insert_audit(database, ticket, request.user, "ticket_created", {"status": "submitted"})
        return success(ticket, status.HTTP_201_CREATED)


class TicketDetailView(APIView):
    def get(self, request, ticket_id):
        ticket = get_ticket(get_database(), ticket_id)
        check_ticket_access(request.user, ticket)
        return success(ticket)

    def patch(self, request, ticket_id):
        database = get_database()
        ticket = get_ticket(database, ticket_id)
        check_ticket_access(request.user, ticket)
        serializer = TicketUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updates = serializer.validated_data.copy()
        note_text = updates.pop("note", None) or updates.pop("notes", None)
        if note_text and note_text.strip():
            database.ticket_comments.insert_one({
                "ticket_id": ticket["_id"],
                "author_id": ObjectId(request.user.id),
                "author_name": getattr(request.user, "name", "Administrator"),
                "body": note_text.strip(),
                "internal_only": True,
                "created_at": now(),
            })
        privileged_fields = {"priority", "assigned_to", "status", "category_id", "department_id", "due_date"}
        if request.user.role == "employee":
            if set(updates) - {"status"}:
                raise PermissionDenied("Employees may only close a resolved ticket.")
            if updates.get("status") != "closed" or ticket["status"] != "resolved":
                raise PermissionDenied("Employees may only close a resolved ticket.")
        elif request.user.role not in {"support", "admin"}:
            raise PermissionDenied()
        if "assigned_to" in updates and request.user.role != "admin":
            raise PermissionDenied("Only an administrator can assign or reassign service requests.")
        if request.user.role in {"support", "admin"} and set(updates) & privileged_fields:
            if "assigned_to" in updates:
                assignee = updates["assigned_to"]
                if assignee:
                    assignee_id = parse_object_id(assignee, "assigned_to")
                    assignee_doc = database.users.find_one({"_id": assignee_id, "role": "support", "is_active": {"$ne": False}})
                    if not assignee_doc:
                        raise ValidationError({"assigned_to": "Choose an active IT support person. Administrator accounts cannot receive assignments."})
                    updates["assigned_to"] = assignee_id
                    updates["assigned_technician"] = assignee_doc.get("name") or assignee_doc.get("email")
                else:
                    updates["assigned_to"] = None
                    updates["assigned_technician"] = None
            if "assigned_to" in updates:
                assignment_changed = str(ticket.get("assigned_to") or "") != str(updates.get("assigned_to") or "")
                if assignment_changed and ticket["status"] in {"resolved", "closed"}:
                    raise ValidationError({"assigned_to": "Completed tickets cannot be reassigned."})
                if assignment_changed and ticket["status"] in {"submitted", "assigned", "in_progress"}:
                    updates["status"] = "assigned" if updates.get("assigned_to") else "submitted"
                    updates["mobile_status"] = "submitted"
                    updates["started_at"] = None
            for field, collection in (("category_id", "categories"), ("department_id", "departments")):
                if field in updates:
                    updates[field] = require_reference(database, collection, updates[field], field)
            if "status" in updates:
                transitions = {
                    "submitted": {"assigned", "in_progress", "resolved"},
                    "assigned": {"submitted", "in_progress", "resolved"},
                    "in_progress": {"submitted", "assigned", "resolved"},
                    "resolved": {"in_progress", "closed"},
                    "closed": set(),
                }
                if updates["status"] != ticket["status"] and updates["status"] not in transitions[ticket["status"]]:
                    raise ValidationError({"status": f"Cannot change status from {ticket['status']} to {updates['status']}."})
                if updates["status"] in {"assigned", "in_progress"}:
                    assignee = updates.get("assigned_to", ticket.get("assigned_to"))
                    if not assignee:
                        raise ValidationError({"assigned_to": "Assign the ticket to an active support user before this status change."})
        elif request.user.role == "employee" and ticket["status"] != "resolved":
            raise PermissionDenied("Only resolved tickets can be closed by employees.")

        if updates.get("status") == "resolved":
            note = updates.get("resolution_note", ticket.get("resolution_note", ""))
            if not note or not note.strip():
                raise ValidationError({"resolution_note": "A resolution note is required before resolving a ticket."})
        if updates.get("assigned_to") and ticket.get("status") == "submitted" and "status" not in updates:
            updates["status"] = "assigned"
        changed = {key: {"from": ticket.get(key), "to": value} for key, value in updates.items() if ticket.get(key) != value}
        if not changed:
            return success(ticket)
        updated_at = now()
        updates["updated_at"] = updated_at
        if updates.get("status") == "resolved":
            updates["resolved_at"] = updated_at
        if updates.get("status") == "closed":
            updates["closed_at"] = updated_at
        if ticket["status"] == "resolved" and updates.get("status") == "in_progress":
            updates["resolved_at"] = None
        result = database.tickets.find_one_and_update(
            {"_id": ticket["_id"], "version": ticket.get("version", 1)},
            {"$set": updates, "$inc": {"version": 1}}, return_document=ReturnDocument.AFTER,
        )
        if not result:
            raise APIException("Ticket changed concurrently; reload and retry.", code="write_conflict")
        insert_audit(database, result, request.user, "ticket_updated", changed)
        if "assigned_to" in changed:
            previous_assignee = ticket.get("assigned_to")
            next_assignee = result.get("assigned_to")
            if previous_assignee and str(previous_assignee) != str(next_assignee):
                notify(database, previous_assignee, "ticket_reassigned", f"Ticket {ticket['number']} was reassigned to another IT support person.", result)
            if next_assignee:
                notify(database, next_assignee, "ticket_assigned", f"Ticket {ticket['number']} was assigned to you.", result)
        if "status" in updates:
            notify(database, ticket["owner_id"], "ticket_status_changed", f"Ticket {ticket['number']} is now {updates['status']}.", result)
        return success(result)


class TicketCommentsView(APIView):
    def get(self, request, ticket_id):
        database = get_database()
        ticket = get_ticket(database, ticket_id)
        check_ticket_access(request.user, ticket)
        query = {"ticket_id": ticket["_id"]}
        if request.user.role == "employee":
            query["internal_only"] = {"$ne": True}
        return paginate_mongo(database.ticket_comments, request, query, [("created_at", 1)])

    def post(self, request, ticket_id):
        database = get_database()
        ticket = get_ticket(database, ticket_id)
        check_ticket_access(request.user, ticket)
        serializer = CommentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        internal_only = serializer.validated_data["internal_only"]
        if internal_only and request.user.role == "employee":
            raise PermissionDenied("Only support staff and administrators can add internal comments.")
        comment = {
            "ticket_id": ticket["_id"], "author_id": ObjectId(request.user.id),
            "author_name": request.user.name or request.user.email,
            "author_role": request.user.role, "body": serializer.validated_data["body"],
            "internal_only": internal_only, "created_at": now(),
        }
        inserted = database.ticket_comments.insert_one(comment)
        comment["_id"] = inserted.inserted_id
        insert_audit(database, ticket, request.user, "comment_added", {"comment_id": str(inserted.inserted_id)})
        recipient = None if internal_only else (
            ticket["owner_id"] if str(ticket["owner_id"]) != request.user.id else ticket.get("assigned_to")
        )
        notify(database, recipient, "ticket_comment", f"A comment was added to ticket {ticket['number']}.", ticket)
        return success(comment, status.HTTP_201_CREATED)


class TicketAuditView(APIView):
    def get(self, request, ticket_id):
        database = get_database()
        ticket = get_ticket(database, ticket_id)
        check_ticket_access(request.user, ticket)
        return paginate_mongo(database.ticket_audit, request, {"ticket_id": ticket["_id"]}, [("created_at", 1)])


class NamedResourcesView(APIView):
    def get(self, request, resource):
        query = {} if request.user.role == "admin" else {"is_active": {"$ne": False}}
        return paginate_mongo(get_database()[resource], request, query, [("name", 1)])

    def post(self, request, resource):
        if request.user.role != "admin":
            raise PermissionDenied("Administrator access is required.")
        serializer = NamedResourceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        document = {**serializer.validated_data, "created_at": now(), "is_active": True}
        inserted = get_database()[resource].insert_one(document)
        document["_id"] = inserted.inserted_id
        database = get_database()
        database.admin_audit.insert_one({
            "actor_id": ObjectId(request.user.id), "actor_email": request.user.email,
            "action": f"{ {'departments': 'department', 'categories': 'category'}[resource] }_created", "target_id": inserted.inserted_id,
            "changes": {"name": document["name"]}, "created_at": now(),
        })
        return success(document, status.HTTP_201_CREATED)


class NamedResourceDetailView(APIView):
    def patch(self, request, resource, resource_id):
        if request.user.role != "admin":
            raise PermissionDenied("Administrator access is required.")
        database = get_database()
        resource_field = "department_id" if resource == "departments" else "category_id"
        target_id = parse_object_id(resource_id, resource_field)
        target = database[resource].find_one({"_id": target_id})
        if not target:
            raise NotFound("Record not found.")
        serializer = NamedResourceUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updates = serializer.validated_data
        changes = {key: {"from": target.get(key), "to": value}
                   for key, value in updates.items() if target.get(key) != value}
        if not changes:
            return success(target)
        updates = {**updates, "updated_at": now()}
        updated = database[resource].find_one_and_update(
            {"_id": target_id}, {"$set": updates}, return_document=ReturnDocument.AFTER,
        )
        database.admin_audit.insert_one({
            "actor_id": ObjectId(request.user.id), "actor_email": request.user.email,
            "action": f"{ {'departments': 'department', 'categories': 'category'}[resource] }_updated", "target_id": target_id,
            "changes": changes, "created_at": now(),
        })
        return success(updated)

    def delete(self, request, resource, resource_id):
        if request.user.role != "admin":
            raise PermissionDenied("Administrator access is required.")
        database = get_database()
        target_id = parse_object_id(resource_id, "resource_id")
        target = database[resource].find_one({"_id": target_id})
        if not target:
            raise NotFound("Record not found.")

        # Soft-delete named resources because existing tickets may reference them.
        database[resource].update_one(
            {"_id": target_id},
            {"$set": {"is_active": False, "updated_at": now()}},
        )
        database.admin_audit.insert_one({
            "actor_id": ObjectId(request.user.id), "actor_email": request.user.email,
            "action": f"{ {'departments': 'department', 'categories': 'category'}[resource] }_deactivated",
            "target_id": target_id, "changes": {"is_active": {"from": target.get("is_active", True), "to": False}},
            "created_at": now(),
        })
        return success({"message": "Record deactivated. Existing ticket history was preserved."})


class AdminAuditView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        return paginate_mongo(
            get_database().admin_audit, request, sort=[("created_at", DESCENDING)],
        )


class TicketAttachmentsView(APIView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, ticket_id):
        database = get_database()
        ticket = get_ticket(database, ticket_id)
        check_ticket_access(request.user, ticket)
        uploaded = request.FILES.get("file")
        if uploaded is None:
            raise ValidationError({"file": "Upload a file using the 'file' field."})
        filename = uploaded.name
        if (
            not filename
            or len(filename) > 255
            or "/" in filename
            or "\\" in filename
            or filename in {".", ".."}
        ):
            raise ValidationError({"file": "Filename must be a simple filename without a path."})
        if uploaded.size > settings.MAX_ATTACHMENT_BYTES:
            raise ValidationError({"file": "File exceeds the maximum allowed size."})
        extension = Path(filename).suffix.lower()
        content_types = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
        }
        content_type = content_types.get(extension)
        reported_type = (uploaded.content_type or "").lower()
        if not content_type or (
            reported_type
            and reported_type != "application/octet-stream"
            and reported_type != content_type
        ):
            raise ValidationError({"file": "File extension does not match the declared content type."})
        data = uploaded.read()
        serializer = AttachmentMetadataSerializer(data={
            "filename": filename, "content_type": content_type, "size": len(data),
        })
        serializer.is_valid(raise_exception=True)
        if uploaded.size != len(data) or not valid_attachment_content(content_type, data):
            raise ValidationError({"file": "File content does not match the declared content type."})
        storage_key = f"{ticket['_id']}/{uuid4().hex}{extension}"
        storage = private_attachment_storage()
        try:
            saved_key = storage.save(storage_key, ContentFile(data))
        except Exception as exc:
            try:
                storage.delete(storage_key)
            except Exception:
                logger.exception("Could not remove a partially saved attachment")
            logger.exception("Could not save an attachment")
            raise AttachmentStorageUnavailable() from exc
        if saved_key != storage_key or not validate_storage_key(saved_key, ticket["_id"]):
            try:
                storage.delete(saved_key)
            except Exception:
                logger.exception("Could not remove attachment saved under an unexpected storage key")
            raise AttachmentStorageUnavailable("Storage returned an invalid attachment key.")
        attachment = {
            "ticket_id": ticket["_id"], "uploaded_by": ObjectId(request.user.id),
            "filename": serializer.validated_data["filename"],
            "content_type": serializer.validated_data["content_type"],
            "size": serializer.validated_data["size"], "storage_key": saved_key, "created_at": now(),
        }
        try:
            inserted = database.attachments.insert_one(attachment)
            attachment["_id"] = inserted.inserted_id
            insert_audit(database, ticket, request.user, "attachment_added", {"attachment_id": str(inserted.inserted_id)})
        except PyMongoError:
            cleanup_failed_attachment(database, storage, saved_key)
            raise
        return success(public_attachment(attachment), status.HTTP_201_CREATED)

    def get(self, request, ticket_id):
        database = get_database()
        ticket = get_ticket(database, ticket_id)
        check_ticket_access(request.user, ticket)
        return paginate_mongo(
            database.attachments, request, {"ticket_id": ticket["_id"]},
            [("created_at", DESCENDING)], transform=public_attachment,
        )


class TicketAttachmentDownloadView(APIView):
    def get(self, request, ticket_id, attachment_id):
        database = get_database()
        ticket = get_ticket(database, ticket_id)
        check_ticket_access(request.user, ticket)
        attachment = database.attachments.find_one({
            "_id": parse_object_id(attachment_id, "attachment_id"),
            "ticket_id": ticket["_id"],
        })
        if not attachment:
            raise NotFound("Attachment not found.")
        storage_key = attachment.get("storage_key")
        if not validate_storage_key(storage_key, ticket["_id"]):
            raise AttachmentStorageUnavailable("Attachment storage metadata is invalid.")
        storage = private_attachment_storage()
        try:
            uploaded_file = storage.open(storage_key, "rb")
        except FileNotFoundError as exc:
            raise NotFound("Attachment file not found.") from exc
        except Exception as exc:
            logger.exception("Could not open attachment storage key %s", storage_key)
            raise AttachmentStorageUnavailable() from exc
        response = FileResponse(
            uploaded_file,
            as_attachment=True,
            filename=attachment["filename"],
            content_type=attachment["content_type"],
        )
        response["Cache-Control"] = "private, no-store"
        return response


class DashboardView(APIView):
    def get(self, request):
        database = get_database()
        match = {}
        if request.user.role == "employee":
            match["owner_id"] = ObjectId(request.user.id)
        status_rows = list(database.tickets.aggregate([
            {"$match": match},
            {"$group": {"_id": "$status", "count": {"$sum": 1}}},
        ]))
        priority_rows = list(database.tickets.aggregate([
            {"$match": match},
            {"$group": {"_id": "$priority", "count": {"$sum": 1}}},
        ]))
        return success({
            "total_tickets": database.tickets.count_documents(match),
            "by_status": {row["_id"]: row["count"] for row in status_rows},
            "by_priority": {row["_id"]: row["count"] for row in priority_rows},
            "unread_notifications": database.notifications.count_documents({
                "user_id": ObjectId(request.user.id), "read": False,
            }),
        })


class NotificationsView(APIView):
    def get(self, request):
        database = get_database()
        query = {"user_id": ObjectId(request.user.id)}
        if request.query_params.get("unread", "").lower() in {"true", "1"}:
            query["read"] = False
        return paginate_mongo(database.notifications, request, query=query)


class NotificationDetailView(APIView):
    def patch(self, request, notification_id):
        if request.data.get("read") is not True:
            raise ValidationError({"read": "Only marking a notification as read is supported."})
        result = get_database().notifications.update_one(
            {"_id": parse_object_id(notification_id, "notification_id"), "user_id": ObjectId(request.user.id)},
            {"$set": {"read": True, "read_at": now()}},
        )
        if not result.matched_count:
            raise NotFound("Notification not found.")
        return success({"id": notification_id, "read": True})