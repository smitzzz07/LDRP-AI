import { useEffect, useRef, useState } from "react";

function answerText({ content, sources = [] }) {
  if (!sources.length) return content;
  const citations = sources.map((source, index) => {
    const details = [source.title || source.source || "Source"];
    if (source.page != null) details.push(`page ${source.page}`);
    if (source.url) details.push(source.url);
    return `${index + 1}. ${details.join(" · ")}`;
  });
  return `${content}\n\nSources\n${citations.join("\n")}`;
}

export default function CopyAnswerButton({ message }) {
  const [status, setStatus] = useState("");
  const timer = useRef(null);
  useEffect(() => () => clearTimeout(timer.current), []);

  async function copy() {
    clearTimeout(timer.current);
    try {
      await navigator.clipboard.writeText(answerText(message));
      setStatus("Answer copied");
    } catch {
      setStatus("Could not copy answer");
    }
    timer.current = setTimeout(() => setStatus(""), 2500);
  }

  return (
    <div className="answer-copy-control">
      <button className="answer-copy-button" type="button" onClick={copy}
        aria-label="Copy answer and sources" title={status || "Copy answer and sources"}>
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
          strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          {status === "Answer copied"
            ? <path d="m5 12 4 4L19 6" />
            : <><rect x="8" y="8" width="12" height="12" rx="2" /><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2" /></>}
        </svg>
      </button>
      <span className="answer-copy-status" role="status">{status}</span>
    </div>
  );
}
