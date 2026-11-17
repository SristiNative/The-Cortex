import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { LogoIcon, LogoWordmark } from "../components/Logo";

const RESET_TOKEN_KEY = "cortex_password_reset_token";

function readResetToken(): string {
  const hash = window.location.hash.startsWith("#") ? window.location.hash.slice(1) : "";
  const fromHash = new URLSearchParams(hash).get("token")?.trim() ?? "";
  if (fromHash) {
    sessionStorage.setItem(RESET_TOKEN_KEY, fromHash);
    window.history.replaceState(null, "", "/reset-password");
    return fromHash;
  }
  return sessionStorage.getItem(RESET_TOKEN_KEY)?.trim() ?? "";
}

export default function ResetPassword() {
  const [token] = useState(readResetToken);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [done, setDone] = useState(false);
  const [pending, setPending] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }
    if (password !== confirm) {
      setError("The passwords do not match.");
      return;
    }
    setPending(true);
    setError("");
    try {
      const response = await fetch("/api/v1/auth/reset-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token, new_password: password }),
      });
      const payload = (await response.json().catch(() => ({}))) as { detail?: unknown; message?: string };
      if (!response.ok) {
        const detail = typeof payload.detail === "string" ? payload.detail : "This reset link is invalid or expired.";
        setError(detail);
        return;
      }
      sessionStorage.removeItem(RESET_TOKEN_KEY);
      setDone(true);
    } catch {
      setError("Cannot reach the API. Start the backend and try the link again.");
    } finally {
      setPending(false);
    }
  }

  return (
    <main style={pageStyle}>
      <div className="cortex-auth-card" style={cardStyle}>
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 12, marginBottom: 8 }}>
          <LogoIcon size={64} glow />
          <LogoWordmark fontSize={28} />
          <h1 style={{ margin: 0, fontSize: 20 }}>Set a new password</h1>
        </div>
        <p style={helpStyle}>
          Reset links come from your organisation administrator. Astra GRC does not email them.
        </p>
        {!token ? (
          <p role="status">This page needs a reset link from your administrator.</p>
        ) : done ? (
          <p role="status">Password updated. Sign in with your new password.</p>
        ) : (
          <form onSubmit={onSubmit} style={{ display: "grid", gap: 12 }}>
            {error ? (
              <p id="reset-error" role="alert" style={{ margin: 0, color: "var(--red)", fontSize: 13 }}>
                {error}
              </p>
            ) : null}
            <label htmlFor="new-password" style={labelStyle}>New password</label>
            <input
              id="new-password"
              type="password"
              required
              minLength={8}
              autoComplete="new-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              style={inputStyle}
            />
            <label htmlFor="confirm-password" style={labelStyle}>Confirm new password</label>
            <input
              id="confirm-password"
              type="password"
              required
              minLength={8}
              autoComplete="new-password"
              value={confirm}
              onChange={(event) => setConfirm(event.target.value)}
              style={inputStyle}
            />
            <button type="submit" disabled={pending} style={buttonStyle}>
              {pending ? "Updating…" : "Update password"}
            </button>
          </form>
        )}
        <p style={{ marginTop: 18, marginBottom: 0, textAlign: "center" }}>
          <Link to="/login">Back to sign in</Link>
        </p>
      </div>
    </main>
  );
}

const pageStyle = {
  minHeight: "100vh",
  background: "var(--bg)",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  padding: 24,
} as const;

const cardStyle = {
  width: "100%",
  maxWidth: 420,
  background: "var(--surface)",
  border: "1px solid var(--border)",
  borderRadius: 12,
  padding: 32,
  boxShadow: "var(--shadow-drop-lg)",
} as const;

const helpStyle = {
  color: "var(--text-secondary)",
  fontSize: 13,
  lineHeight: 1.5,
  textAlign: "center" as const,
};

const labelStyle = {
  color: "var(--text-secondary)",
  fontSize: 12,
} as const;

const inputStyle = {
  width: "100%",
  padding: "10px 12px",
  borderRadius: 8,
  border: "1px solid var(--border)",
  background: "var(--card)",
  color: "var(--text)",
  fontSize: 14,
  boxSizing: "border-box" as const,
};

const buttonStyle = {
  width: "100%",
  padding: "12px 16px",
  borderRadius: 8,
  background: "var(--blue)",
  border: "none",
  color: "var(--on-accent)",
  fontSize: 14,
  fontWeight: "bold" as const,
  cursor: "pointer",
};
