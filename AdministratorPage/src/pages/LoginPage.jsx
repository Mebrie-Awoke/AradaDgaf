import {
  ArrowRight,
  Eye,
  EyeOff,
  LockKeyhole,
  Mail,
  ShieldCheck,
} from "lucide-react";
import { useState } from "react";
import { useAuth } from "../context/AuthContext";
import "./LoginPage.css";

export default function LoginPage() {
  const { login } = useAuth();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event) {
    event.preventDefault();
    setError("");
    setBusy(true);

    try {
      await login(email.trim(), password);
    } catch (err) {
      setError(err.message || "Unable to sign in. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="arada-login-page">
      <section className="arada-login-shell" aria-label="Administrator sign in">
        <aside className="arada-login-visual">
          <div className="arada-visual-shade" aria-hidden="true" />

          <div className="arada-visual-topline">
            <span className="arada-visual-dot" />
            <span>ARADA SUB CITY · DIGITAL SERVICES</span>
          </div>

          <div className="arada-visual-copy">
            <div className="arada-visual-kicker">MY DASHBOARD</div>
            <h1>ADMIN LOGIN</h1>
            <p>Secure access to the Arada Sub City administration workspace.</p>
          </div>

          <div className="arada-visual-footer">
            <span>ARADA SUB CITY ADMINISTRATION</span>
            <span className="arada-footer-dot">•</span>
            <span>ADDIS ABABA, ETHIOPIA</span>
          </div>
        </aside>

        <section className="arada-login-panel">
          <div className="arada-login-brand">
            <img
              className="arada-login-logo"
              src="/images/arada-logo.png"
              alt="Arada Sub City Administration logo"
            />
            <div className="arada-login-brand-text">
              <strong>ARADA SUB CITY</strong>
              <span>ADMINISTRATION</span>
            </div>
          </div>

          <form className="arada-login-form" onSubmit={submit}>
            <div className="arada-form-heading">
              <h2>WELCOME BACK!</h2>
              <p>Please sign in to view your dashboard.</p>
            </div>

            <div className="arada-login-field">
              <label htmlFor="admin-email">Email address</label>
              <div className="arada-login-input-wrap">
                <Mail size={18} aria-hidden="true" />
                <input
                  id="admin-email"
                  type="email"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  placeholder="Enter your administrator email"
                  autoComplete="username"
                  required
                />
              </div>
            </div>

            <div className="arada-login-field">
              <label htmlFor="admin-password">Password</label>
              <div className="arada-login-input-wrap">
                <LockKeyhole size={18} aria-hidden="true" />
                <input
                  id="admin-password"
                  type={visible ? "text" : "password"}
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder="Enter your password"
                  autoComplete="current-password"
                  required
                />
                <button
                  type="button"
                  className="arada-password-toggle"
                  onClick={() => setVisible((value) => !value)}
                  aria-label={visible ? "Hide password" : "Show password"}
                >
                  {visible ? <EyeOff size={18} /> : <Eye size={18} />}
                </button>
              </div>
            </div>

            {error && (
              <div className="arada-login-error" role="alert">
                {error}
              </div>
            )}

            <button className="arada-login-submit" type="submit" disabled={busy}>
              <span>{busy ? "Signing in..." : "LOGIN"}</span>
              <ArrowRight size={18} />
            </button>

            <div className="arada-login-assurance">
              <ShieldCheck size={16} />
              <span>Secure administrator access</span>
            </div>
          </form>

          <div className="arada-login-panel-footer">
            © {new Date().getFullYear()} Arada Sub City Administration
          </div>
        </section>
      </section>
    </main>
  );
}
