import { useEffect, useState } from "react";
import { LockKeyhole, Save, UserRound, RefreshCw } from "lucide-react";
import { apiRequest, unwrap } from "../api/client";
import { useAuth } from "../context/AuthContext";

export default function ProfilePage() {
  const { token, user, updateUser } = useAuth();
  const [profile, setProfile] = useState({ name: user?.name || "", email: user?.email || "" });
  const [passwords, setPasswords] = useState({ current_password: "", new_password: "", confirm_password: "" });
  const [loading, setLoading] = useState(true);
  const [savingProfile, setSavingProfile] = useState(false);
  const [savingPassword, setSavingPassword] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function loadProfile() {
    setLoading(true);
    setError("");
    try {
      const data = unwrap(await apiRequest("/v1/admin/profile/", { token }));
      if (!data?.user) throw new Error("The server returned an invalid profile response.");
      setProfile({ name: data.user.name || "", email: data.user.email || "" });
      updateUser(data.user);
    } catch (err) {
      setError(err.message || "Unable to load your administrator profile.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { loadProfile(); }, [token]);

  async function saveProfile(event) {
    event.preventDefault();
    setError("");
    setNotice("");
    setSavingProfile(true);
    try {
      const data = unwrap(await apiRequest("/v1/admin/profile/", {
        token, method: "PATCH", body: profile,
      }));
      if (!data?.user) throw new Error("The server did not return the updated profile.");
      updateUser(data.user);
      setProfile({ name: data.user.name || "", email: data.user.email || "" });
      setNotice("Your profile details have been updated.");
    } catch (err) {
      setError(err.message || "Unable to update your profile.");
    } finally {
      setSavingProfile(false);
    }
  }

  async function changePassword(event) {
    event.preventDefault();
    setError("");
    setNotice("");
    if (passwords.new_password !== passwords.confirm_password) {
      setError("The new password and confirmation do not match.");
      return;
    }
    setSavingPassword(true);
    try {
      const data = unwrap(await apiRequest("/v1/admin/profile/", {
        token, method: "POST",
        body: { current_password: passwords.current_password, new_password: passwords.new_password },
      }));
      setPasswords({ current_password: "", new_password: "", confirm_password: "" });
      setNotice(data?.message || "Your password has been changed.");
    } catch (err) {
      setError(err.message || "Unable to change your password.");
    } finally {
      setSavingPassword(false);
    }
  }

  const fieldStyle = { width: "100%", border: "1px solid #e2e7ef", borderRadius: 7, padding: "11px 12px", color: "#394861", background: "#fff", fontSize: 13, marginTop: 7 };
  const labelStyle = { display: "block", fontSize: 12, fontWeight: 700, color: "#66748a", marginBottom: 17 };

  return (
    <>
      <div className="page-heading">
        <div><div className="eyebrow">ACCOUNT SETTINGS</div><h1>My profile</h1><p>Manage your administrator account details and security.</p></div>
        <button className="secondary-btn" onClick={loadProfile} disabled={loading}><RefreshCw size={15}/> Refresh</button>
      </div>

      {error && <div className="alert-error" role="alert">{error}</div>}
      {notice && <div className="alert-success" role="status">{notice}</div>}

      {loading ? <div className="panel">Loading your profile…</div> : (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))", gap: 18, alignItems: "start" }}>
          <section className="panel">
            <div className="panel-heading"><div><h3><UserRound size={16} style={{ verticalAlign: "middle", marginRight: 7 }}/>Profile information</h3><p>Update the name and email used for your administrator account.</p></div></div>
            <form onSubmit={saveProfile}>
              <label style={labelStyle}>Full name<input style={fieldStyle} required minLength={2} maxLength={120} value={profile.name} onChange={e => setProfile(p => ({ ...p, name: e.target.value }))}/></label>
              <label style={labelStyle}>Email address<input style={fieldStyle} type="email" required maxLength={254} value={profile.email} onChange={e => setProfile(p => ({ ...p, email: e.target.value }))}/></label>
              <button className="primary-btn" type="submit" disabled={savingProfile}><Save size={15}/>{savingProfile ? "Saving…" : "Save profile"}</button>
            </form>
          </section>

          <section className="panel">
            <div className="panel-heading"><div><h3><LockKeyhole size={16} style={{ verticalAlign: "middle", marginRight: 7 }}/>Change password</h3><p>Confirm your current password before setting a new one.</p></div></div>
            <form onSubmit={changePassword}>
              <label style={labelStyle}>Current password<input style={fieldStyle} type="password" autoComplete="current-password" required value={passwords.current_password} onChange={e => setPasswords(p => ({ ...p, current_password: e.target.value }))}/></label>
              <label style={labelStyle}>New password<input style={fieldStyle} type="password" autoComplete="new-password" minLength={8} required value={passwords.new_password} onChange={e => setPasswords(p => ({ ...p, new_password: e.target.value }))}/></label>
              <label style={labelStyle}>Confirm new password<input style={fieldStyle} type="password" autoComplete="new-password" minLength={8} required value={passwords.confirm_password} onChange={e => setPasswords(p => ({ ...p, confirm_password: e.target.value }))}/></label>
              <p style={{ fontSize: 11, color: "#8994a7", margin: "-5px 0 17px" }}>Use at least 8 characters, including a letter and a number.</p>
              <button className="primary-btn" type="submit" disabled={savingPassword}><LockKeyhole size={15}/>{savingPassword ? "Updating…" : "Change password"}</button>
            </form>
          </section>
        </div>
      )}
    </>
  );
}
