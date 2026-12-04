import { useEffect, useRef, useState } from "react";

let scriptPromise;

function loadRecaptcha() {
  if (window.grecaptcha?.render) return Promise.resolve(window.grecaptcha);
  scriptPromise ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "https://www.google.com/recaptcha/api.js?render=explicit";
    script.async = true;
    script.onload = () => window.grecaptcha.ready(() => resolve(window.grecaptcha));
    script.onerror = () => {
      script.remove();
      scriptPromise = undefined;
      reject(new Error("reCAPTCHA could not load."));
    };
    document.head.append(script);
  });
  return scriptPromise;
}

export default function Recaptcha({ siteKey, onToken }) {
  const container = useRef(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const widget = document.createElement("div");
    container.current.append(widget);
    let active = true;
    loadRecaptcha().then((captcha) => {
      if (!active) return;
      captcha.render(widget, {
        sitekey: siteKey,
        theme: "dark",
        size: widget.clientWidth < 304 ? "compact" : "normal",
        callback: onToken,
        "expired-callback": () => onToken(""),
        "error-callback": () => {
          onToken("");
          setError("reCAPTCHA verification failed. Please retry.");
        },
      });
    }).catch(() => {
      if (active) setError("reCAPTCHA could not load. Please retry.");
    });
    return () => {
      active = false;
      widget.remove();
    };
  }, [siteKey, onToken, attempt]);

  return (
    <>
      <div ref={container} />
      {error && (
        <div className="auth-error" role="alert">
          {error}{" "}
          <button className="forgot-password" type="button" onClick={() => {
            setError("");
            setAttempt((value) => value + 1);
          }}>Retry</button>
        </div>
      )}
    </>
  );
}
