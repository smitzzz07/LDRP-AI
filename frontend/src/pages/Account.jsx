import LdrpLogo from "../LdrpLogo";

export default function Account({ user, onLogout }) {
  return (
    <main className="auth-page account-page">
      <div className="auth-background" aria-hidden="true">
        <div className="auth-glow auth-glow-one" />
        <div className="auth-glow auth-glow-two" />
      </div>
      <section className="auth-card account-card" aria-labelledby="account-title">
        <a className="account-back" href="#chat"><span aria-hidden="true">←</span> Back to chat</a>
        <div className="auth-logo">
          <LdrpLogo />
          <div>
            <h1 id="account-title">Your account</h1>
            <span>LDRP-ITR AI Assistant</span>
          </div>
        </div>
        <dl className="account-details">
          <div><dt>Full name</dt><dd>{user.name || "User"}</dd></div>
          <div><dt>Email address</dt><dd>{user.email || "Unavailable"}</dd></div>
          {user.id != null && <div><dt>Account ID</dt><dd>{user.id}</dd></div>}
        </dl>
        <button type="button" className="auth-submit" onClick={onLogout}>Sign out</button>
      </section>
    </main>
  );
}
