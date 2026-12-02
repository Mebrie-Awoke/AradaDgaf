from datetime import datetime, timedelta, timezone

from bson import ObjectId
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from pymongo import DESCENDING

from .db import get_database
from .permissions import IsAdmin
from .utils import json_safe


def now():
    return datetime.now(timezone.utc)


def success(data):
    return Response({"success": True, "data": json_safe(data)}, status=status.HTTP_200_OK)


class ActivityReportsView(APIView):
    """Administrator-only exports built from existing ticket and audit history."""
    permission_classes = [IsAdmin]

    def get(self, request):
        database = get_database()
        report_type = request.query_params.get("type", "all")
        if report_type not in {"staff", "all", "admin"}:
            raise ValidationError({"type": "Choose staff, all, or admin."})

        def day(value, field, end=False):
            if not value:
                return None
            parsed = parse_date(value)
            if not parsed:
                raise ValidationError({field: "Use YYYY-MM-DD."})
            result = datetime.combine(parsed, datetime.min.time(), tzinfo=timezone.utc)
            return result + (timedelta(days=1) if end else timedelta())

        start = day(request.query_params.get("from"), "from")
        end = day(request.query_params.get("to"), "to", end=True)
        if start and end and start >= end:
            raise ValidationError({"to": "The end date must be on or after the start date."})

        def date_filter(field="created_at"):
            result = {}
            if start:
                result["$gte"] = start
            if end:
                result["$lt"] = end
            return {field: result} if result else {}

        period = {"from": request.query_params.get("from"), "to": request.query_params.get("to")}
        if report_type == "admin":
            events = list(database.admin_audit.find({
                "actor_id": ObjectId(request.user.id), **date_filter()
            }).sort("created_at", DESCENDING).limit(5000))
            return success({
                "type": "admin", "generated_at": now(), "period": period,
                "administrator": {"name": request.user.name or request.user.email, "email": request.user.email},
                "events": events, "summary": {"total_actions": len(events)},
            })

        selected = request.query_params.get("staff_id")
        if report_type == "staff":
            if not selected or not ObjectId.is_valid(selected):
                raise ValidationError({"staff_id": "Select a valid staff member."})
            people = list(database.users.find({"_id": ObjectId(selected), "role": "support"}, {"password": 0}))
            if not people:
                raise ValidationError({"staff_id": "IT support staff member was not found."})
        else:
            people = list(database.users.find({"role": "support"}, {"password": 0}))

        staff = []
        for person in people:
            person_id = person["_id"]
            events = list(database.ticket_audit.find({
                "actor_id": person_id, **date_filter()
            }).sort("created_at", DESCENDING).limit(5000))
            ticket_query = {"$or": [
                {"assigned_to": person_id},
                {"work_record.recorded_by": person_id},
            ]}
            ticket_query.update(date_filter("updated_at"))
            tickets = list(database.tickets.find(ticket_query).sort("updated_at", DESCENDING).limit(5000))
            work_items = []
            for ticket in tickets:
                work = ticket.get("work_record") or {}
                if work.get("recorded_by") and work["recorded_by"] != person_id:
                    continue
                work_items.append({
                    "ticket_number": ticket.get("number", ""),
                    "title": ticket.get("title", ""),
                    "status": ticket.get("status", ""),
                    "priority": ticket.get("priority", ""),
                    "assigned_technician": ticket.get("assigned_technician") or person.get("name") or person.get("email"),
                    "problem": ticket.get("description", ""),
                    "resolution": ticket.get("resolution_note") or work.get("problem_description", ""),
                    "outcome": work.get("outcome", ""),
                    "created_at": ticket.get("created_at"),
                    "started_at": ticket.get("started_at"),
                    "resolved_at": ticket.get("resolved_at") or work.get("solution_date_time"),
                })
            staff.append({
                "id": str(person["_id"]), "name": person.get("name") or person.get("email"),
                "email": person.get("email", ""), "work_items": work_items, "events": events,
                "summary": {
                    "requests_involved": len(work_items),
                    "completed": sum(1 for item in work_items if item["status"] == "resolved"),
                    "outstanding": sum(1 for item in work_items if item["status"] in {"submitted", "assigned", "in_progress"}),
                    "recorded_actions": len(events),
                },
            })

        return success({
            "type": report_type, "generated_at": now(), "period": period, "staff": staff,
            "summary": {
                "staff_count": len(staff),
                "requests_involved": sum(person["summary"]["requests_involved"] for person in staff),
                "completed": sum(person["summary"]["completed"] for person in staff),
                "outstanding": sum(person["summary"]["outstanding"] for person in staff),
                "recorded_actions": sum(person["summary"]["recorded_actions"] for person in staff),
            },
        })
