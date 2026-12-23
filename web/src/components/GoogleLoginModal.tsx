import { FormEvent, useState } from "react";
import { createPortal } from "react-dom";

interface Props {
  /** Sign in via the Cognito Hosted UI (Google federation). */
  cognitoLogin?: boolean;
  onLocalUserId?: (userId: string) => void;
  localAuthBypass?: boolean;
  error?: string | null;
  projectName?: string | null;
}

function isBrowserLocalHost(): boolean {
  const host = window.location.hostname.toLowerCase();
  return (
    host === "localhost" ||
    host === "127.0.0.1" ||
    host === "::1" ||
    host.endsWith(".local")
  );
}

function GoogleMark({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 48 48" aria-hidden="true">
      <path
        fill="#EA4335"
        d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"
      />
      <path
        fill="#4285F4"
        d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"
      />
      <path
        fill="#FBBC05"
        d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"
      />
      <path
        fill="#34A853"
        d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"
      />
    </svg>
  );
}

export function GoogleLoginModal({
  cognitoLogin = false,
  onLocalUserId,
  localAuthBypass = false,
  error,
  projectName,
}: Props) {
  const title = (projectName || "OB Note").trim() || "OB Note";
  const [scriptError, setScriptError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const showLocalBypass = Boolean(localAuthBypass || isBrowserLocalHost());

  function handleGoogleClick() {
    setScriptError(null);
    if (!cognitoLogin) {
      setScriptError("Cognito 로그인이 설정되지 않았습니다.");
      return;
    }
    setBusy(true);
    window.location.assign("/api/session/cognito/login");
  }

  function handleLocalSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!onLocalUserId) return;
    const form = new FormData(e.currentTarget);
    const userId = String(form.get("user_id") ?? "").trim();
    if (userId) onLocalUserId(userId);
  }

  const displayError = error || scriptError;
  const loginBusy = busy || displayError === "로그인 중…";

  const googleButton = (
    <button
      type="button"
      className="auth-google-btn"
      onClick={handleGoogleClick}
      disabled={loginBusy || !cognitoLogin}
    >
      <GoogleMark className="auth-google-mark" />
      <span>{loginBusy ? "Google 연결 중…" : "Google로 계속하기"}</span>
    </button>
  );

  return createPortal(
    <div className="auth-screen">
      <div className="auth-backdrop" aria-hidden="true" />
      <div
        className="modal-overlay auth-overlay"
        role="dialog"
        aria-modal="true"
        aria-labelledby="google-login-title"
      >
        <div className="auth-card">
          <div className="auth-card-glow" aria-hidden="true" />
          <div className="auth-brand-mark" aria-hidden="true" />
          <h2 id="google-login-title">{title}</h2>

          {showLocalBypass && onLocalUserId ? (
            <>
              <p className="auth-subtitle">시작하려면 User ID를 입력하세요.</p>
              {displayError && <p className="modal-error">{displayError}</p>}
              <form className="local-auth-bypass" onSubmit={handleLocalSubmit}>
                <label className="auth-field">
                  <span className="auth-field-label">User ID</span>
                  <input
                    name="user_id"
                    placeholder="예: user01"
                    autoComplete="username"
                    autoFocus
                    required
                  />
                </label>
                <button type="submit" className="auth-primary-btn">
                  시작하기
                </button>
              </form>
              <div className="google-login-divider">
                <span>또는</span>
              </div>
              {googleButton}
            </>
          ) : (
            <>
              <p className="auth-subtitle">시작하려면 Google 계정으로 로그인하세요.</p>
              {displayError && <p className="modal-error">{displayError}</p>}
              {!cognitoLogin && (
                <p className="modal-error">Cognito 로그인이 설정되지 않았습니다.</p>
              )}
              {googleButton}
            </>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}
