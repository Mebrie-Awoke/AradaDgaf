import { Download, FileText, RefreshCw, Users, ShieldCheck, ClipboardList } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { apiRequest, unwrap } from "../api/client";
import { useAuth } from "../context/AuthContext";

const today = new Date().toISOString().slice(0, 10);
const monthAgo = new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10);
const dateText = (value) => value ? new Date(value).toLocaleString() : "—";
const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
const csvCell = (value) => '"' + String(value ?? "").replace(/"/g, '""') + '"';
const readableError = (error, fallback) => {
  const status = error?.statusCode;
  if (!status && (error instanceof TypeError || /fetch|network|load failed/i.test(error?.message || ""))) {
    return "Unable to connect to the server. Check your internet connection and try again.";
  }
  if (status === 400) return error.message || "Some report filters are invalid. Check the selected dates and staff member.";
  if (status === 401) return "Your session has expired. Sign in again to continue.";
  if (status === 403) return "You do not have permission to access these reports.";
  if (status === 404) return "The reports service was not found. The backend may need its latest deployment.";
  if (status >= 500) return "The server encountered a problem. Please try again in a moment.";
  return error?.message || fallback;
};
const staffListFrom = (response) => {
  const data = unwrap(response);
  const list = Array.isArray(data) ? data : data?.results || data?.users || data?.items;
  if (!Array.isArray(list)) throw new Error("The server returned an unexpected staff list. Refresh and try again.");
  return list;
};

export default function ReportsPage() {
  const { token, user } = useAuth();
  const [type, setType] = useState("all");
  const [staffId, setStaffId] = useState("");
  const [from, setFrom] = useState(monthAgo);
  const [to, setTo] = useState(today);
  const [staff, setStaff] = useState([]);
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(false);
  const [staffLoading, setStaffLoading] = useState(false);
  const [staffError, setStaffError] = useState("");
  const [error, setError] = useState("");

  const loadStaff = useCallback(async () => {
    setStaffLoading(true);
    setStaffError("");
    try {
      const response = await apiRequest("/v1/users/?role=support&page=1&page_size=100", { token });
      setStaff(staffListFrom(response));
    } catch (err) {
      setStaffError(readableError(err, "Unable to load IT personnel."));
      throw err;
    } finally {
      setStaffLoading(false);
    }
  }, [token]);

  useEffect(() => {
    loadStaff().catch(() => {});
  }, [loadStaff]);

  const query = useMemo(() => {
    const params = new URLSearchParams({ type });
    if (from) params.set("from", from);
    if (to) params.set("to", to);
    if (type === "staff" && staffId) params.set("staff_id", staffId);
    return params.toString();
  }, [type, staffId, from, to]);

  const generate = useCallback(async () => {
    if (from && to && from > to) {
      setError("The start date must be on or before the end date.");
      return;
    }
    if (type === "staff" && !staffId) {
      setError("Select an IT staff member before generating an individual report.");
      return;
    }
    setLoading(true); setError(""); setReport(null);
    try {
      const response = await apiRequest("/v1/admin/reports/?" + query, { token });
      const data = unwrap(response);
      if (!data || typeof data !== "object") throw new Error("The server returned an invalid report. Please try again.");
      setReport(data);
    } catch (err) {
      setError(readableError(err, "Unable to generate this report."));
    } finally { setLoading(false); }
  }, [query, token]);

  const staffRows = report?.staff || [];
  const activities = type === "admin" ? (report?.events || []) : staffRows.flatMap((person) =>
    (person.work_items || []).map((item) => ({ ...item, staff_name: person.name, kind: "Work record" }))
      .concat((person.events || []).map((event) => ({ ...event, staff_name: person.name, kind: "Activity event" }))
    )
  );

  function exportCsv() {
    if (!report) return;
    const rows = type === "admin"
      ? [["Date", "Administrator", "Action", "Target user", "Details"], ...report.events.map((event) => [
          dateText(event.created_at), report.administrator?.name, event.action, event.target_user_id, JSON.stringify(event.changes || {}),
        ])]
      : [["Staff member", "Record type", "Date", "Ticket", "Title / action", "Status / outcome", "Priority", "Details"],
          ...staffRows.flatMap((person) => [
            ...(person.work_items || []).map((item) => [person.name, "Work record", dateText(item.resolved_at || item.created_at), item.ticket_number, item.title || item.problem, item.outcome || item.status, item.priority, item.resolution || item.problem]),
            ...(person.events || []).map((event) => [person.name, "Activity event", dateText(event.created_at), event.ticket_number, event.action, "", "", JSON.stringify(event.changes || {})]),
          ])];
    const csv = "\uFEFF" + rows.map((row) => row.map(csvCell).join(",")).join("\r\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a"); link.href = url;
    link.download = "aradadgaf-" + type + "-activity-report.csv"; link.click();
    URL.revokeObjectURL(url);
  }

  function exportPdf() {
    if (!report) return;
    const heading = type === "admin" ? "Administrator activity report" : type === "staff" ? "Individual staff work report" : "All staff work report";
    const summary = type === "admin"
      ? [["Recorded administrative actions", report.summary?.total_actions || 0]]
      : [["IT personnel", report.summary?.staff_count || 0], ["Requests involved", report.summary?.requests_involved || 0], ["Completed", report.summary?.completed || 0], ["Outstanding", report.summary?.outstanding || 0], ["Recorded actions", report.summary?.recorded_actions || 0]];
    const body = type === "admin"
      ? report.events.map((event) => "<tr><td>" + escapeHtml(dateText(event.created_at)) + "</td><td>" + escapeHtml(event.action) + "</td><td>" + escapeHtml(event.actor_email || report.administrator?.email) + "</td><td>" + escapeHtml(JSON.stringify(event.changes || {})) + "</td></tr>").join("")
      : staffRows.map((person) => {
          const rows = (person.work_items || []).map((item) => "<tr><td>" + escapeHtml(item.ticket_number) + "</td><td>" + escapeHtml(item.title || item.problem) + "</td><td>" + escapeHtml(item.status) + "</td><td>" + escapeHtml(item.priority) + "</td><td>" + escapeHtml(item.outcome) + "</td><td>" + escapeHtml(dateText(item.resolved_at || item.created_at)) + "</td></tr>").join("");
          return "<tr class='group'><td colspan='6'>" + escapeHtml(person.name) + " · " + escapeHtml(person.email) + "</td></tr>" + (rows || "<tr><td colspan='6'>No matching work records for this period.</td></tr>");
        }).join("");
    const headers = type === "admin" ? "<th>Date</th><th>Action</th><th>Administrator</th><th>Details</th>" : "<th>Ticket</th><th>Request</th><th>Status</th><th>Priority</th><th>Outcome</th><th>Date</th>";
    const html = "<!doctype html><html><head><meta charset='utf-8'><title>" + heading + "</title><style>body{font:12px Arial,sans-serif;color:#172033;padding:28px}h1{font-size:22px;margin:0 0 6px}.muted{color:#64748b}.summary{display:flex;gap:18px;flex-wrap:wrap;margin:22px 0}.metric{border:1px solid #dbe2ea;padding:12px;min-width:110px}.metric b{display:block;font-size:20px;margin-top:5px}table{width:100%;border-collapse:collapse;margin-top:16px}th,td{border:1px solid #dbe2ea;padding:8px;text-align:left;vertical-align:top}th{background:#f1f5f9}.group td{background:#eaf0f6;font-weight:bold}.footer{margin-top:24px;color:#64748b;font-size:10px}@media print{body{padding:0}.metric,table{break-inside:avoid}}</style></head><body><h1>" + heading + "</h1><div class='muted'>Arada Subcity Administration · Generated " + escapeHtml(dateText(report.generated_at)) + " · Period " + escapeHtml(from || "All time") + " to " + escapeHtml(to || "Present") + "</div><div class='summary'>" + summary.map(([label, value]) => "<div class='metric'>" + escapeHtml(label) + "<b>" + escapeHtml(value) + "</b></div>").join("") + "</div><table><thead><tr>" + headers + "</tr></thead><tbody>" + body + "</tbody></table><div class='footer'>This report reflects activity recorded in AradaDgaf. It does not include work performed outside the system.</div><script>window.onload=()=>window.print()<\/script></body></html>";
    const win = window.open("", "_blank");
    if (!win) { setError("Allow pop-ups to open the printable report."); return; }
    win.document.write(html); win.document.close();
  }

  return <>
    <div className="page-heading">
      <div><div className="eyebrow">PERFORMANCE & ACCOUNTABILITY</div><h1>Activity reports</h1>
        <p>Review recorded IT work and export clear reports for selected periods.</p></div>
      <button className="secondary-btn" onClick={() => { setReport(null); generate(); }} disabled={loading}><RefreshCw size={16}/> Refresh report</button>
    </div>
    {error && <div className="alert-error" role="alert" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
      <span>{error}</span><button type="button" className="secondary-btn" onClick={() => { setError(""); generate(); }} disabled={loading}>Try again</button>
    </div>}
    {staffError && <div className="alert-error" role="alert" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, marginBottom: 16 }}>
      <span>{staffError}</span><button type="button" className="secondary-btn" onClick={() => loadStaff().catch(() => {})} disabled={staffLoading}>
        <RefreshCw size={15}/>{staffLoading ? "Retrying…" : "Retry loading staff"}
      </button>
    </div>}
    <section className="panel" style={{ marginBottom: 20 }}>
      <div className="panel-heading"><div><h3>Build a report</h3><p>Choose whose recorded activities you want to review.</p></div><FileText size={20}/></div>
      <div className="form-grid">
        <div className="form-field"><label htmlFor="report-type">Report type</label><select id="report-type" value={type} onChange={(e) => { setType(e.target.value); setReport(null); }}>
          <option value="all">All IT staff</option><option value="staff">Individual staff member</option><option value="admin">My administrator activity</option>
        </select></div>
        {type === "staff" && <div className="form-field"><label htmlFor="report-staff">IT staff member</label><select id="report-staff" value={staffId} onChange={(e) => setStaffId(e.target.value)} disabled={staffLoading || !!staffError}>
          <option value="">{staffLoading ? "Loading IT personnel…" : staffError ? "Unable to load staff" : staff.length ? "Select staff member" : "No IT personnel found"}</option>
          {staff.map((person) => <option key={person.id || person._id} value={person.id || person._id}>{person.name || person.full_name || person.email}</option>)}
        </select>{!staffLoading && !staffError && !staff.length && <p className="muted">No IT support personnel are currently available.</p>}</div>}
        <div className="form-field"><label htmlFor="report-from">From</label><input id="report-from" type="date" value={from} max={to || undefined} onChange={(e) => setFrom(e.target.value)}/></div>
        <div className="form-field"><label htmlFor="report-to">To</label><input id="report-to" type="date" value={to} min={from || undefined} max={today} onChange={(e) => setTo(e.target.value)}/></div>
      </div>
      <div className="modal-actions" style={{ marginTop: 18 }}>
        <button className="primary-btn" onClick={generate} disabled={loading || (type === "staff" && (!staffId || staffLoading || !!staffError))}><FileText size={16}/>{loading ? "Generating…" : "Generate report"}</button>
      </div>
    </section>

    {report && <>
      <div className="page-heading" style={{ marginTop: 24 }}>
        <div><div className="eyebrow">REPORT RESULTS</div><h2 style={{ margin: 0 }}>{type === "admin" ? "My administrator activity" : type === "staff" ? (staffRows[0]?.name || "Staff work report") : "All IT staff work"}</h2>
          <p>Period: {from || "All time"} — {to || "Present"} · Generated {dateText(report.generated_at)}</p></div>
        <div className="heading-actions"><button className="secondary-btn" onClick={exportCsv}><Download size={16}/> Export CSV</button><button className="primary-btn" onClick={exportPdf}><FileText size={16}/> Print / Save PDF</button></div>
      </div>
      <div className="people-stats">
        {(type === "admin" ? [["Recorded actions", report.summary?.total_actions || 0, ShieldCheck]] : [
          ["IT personnel", report.summary?.staff_count || 0, Users],
          ["Requests involved", report.summary?.requests_involved || 0, ClipboardList],
          ["Completed", report.summary?.completed || 0, FileText],
          ["Outstanding", report.summary?.outstanding || 0, RefreshCw],
        ]).map(([label, value, Icon]) => <div className="mini-stat" key={label}><Icon size={18}/><span>{label}</span><b>{value}</b></div>)}
      </div>
      {type === "admin" ? <section className="panel"><div className="panel-heading"><div><h3>Administrative actions</h3><p>Actions attributed to your signed-in administrator account.</p></div></div>
        {report.events?.length ? <div className="table-wrap"><table><thead><tr><th>Date</th><th>Action</th><th>Target</th><th>Details</th></tr></thead><tbody>{report.events.map((event, index) => <tr key={event.id || index}><td>{dateText(event.created_at)}</td><td>{String(event.action || "System event").replaceAll("_", " ")}</td><td>{event.target_user_id ? "User account" : event.target_id ? "System resource" : "—"}</td><td>{JSON.stringify(event.changes || {})}</td></tr>)}</tbody></table></div> : <div className="empty-state">No administrative actions were recorded in this period.</div>}
      </section> : <div className="report-staff-list">{staffRows.map((person) => <section className="panel" key={person.id} style={{ marginBottom: 16 }}>
        <div className="panel-heading"><div><h3>{person.name}</h3><p>{person.email} · {person.summary.requests_involved} requests · {person.summary.completed} completed · {person.summary.outstanding} outstanding</p></div><span className="live-tag">IT SUPPORT</span></div>
        {person.work_items?.length ? <div className="table-wrap"><table><thead><tr><th>Ticket</th><th>Request</th><th>Status</th><th>Priority</th><th>Outcome / resolution</th><th>Completed / created</th></tr></thead><tbody>{person.work_items.map((item, index) => <tr key={item.ticket_number + index}><td>{item.ticket_number}</td><td>{item.title || item.problem || "—"}</td><td>{String(item.status || "—").replaceAll("_", " ")}</td><td>{item.priority || "—"}</td><td>{item.outcome || item.resolution || "—"}</td><td>{dateText(item.resolved_at || item.created_at)}</td></tr>)}</tbody></table></div> : <div className="empty-state">No matching work records for this period.</div>}
        {person.events?.length > 0 && <div style={{ padding: "14px 18px" }}><b>Recorded actions</b><p className="muted">{person.events.map((event) => String(event.action || "activity").replaceAll("_", " ")).join(" · ")}</p></div>}
      </section>)}
      {!staffRows.length && <section className="panel"><div className="empty-state">No IT support personnel found.</div></section>}
      </div>}
    </>}
  </>;
}
