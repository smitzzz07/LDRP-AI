import { useEffect, useRef } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import highlighter from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import python from "highlight.js/lib/languages/python";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import "highlight.js/styles/github-dark.css";

for (const [name, language] of Object.entries({ bash, javascript, json, python, sql, typescript })) {
  highlighter.registerLanguage(name, language);
}

const codeSegment = /(```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]+`)/g;

function Code({ className, children }) {
  const ref = useRef(null);
  const language = /^language-([\w-]+)$/.exec(className || "")?.[1];
  const text = String(children ?? "");
  useEffect(() => {
    const element = ref.current;
    element.textContent = text;
    delete element.dataset.highlighted;
    if (language && text.length <= 20000 && highlighter.getLanguage(language)) {
      highlighter.highlightElement(element);
    }
  }, [language, text]);

  return <code ref={ref} className={className} />;
}

export default function AnswerMarkdown({ content = "", sources = [] }) {
  const markup = content.split(codeSegment).map((segment, index) => {
    if (index % 2) return segment;
    return segment
      .replace(/\\\*\\\*([^*\n]+)\\\*\\\*/g, "**$1**")
      .replace(/^(\s*)\\(?=#{1,6} |[-+] )/gm, "$1");
  }).join("");

  const references = sources.flatMap((source, index) => {
    try {
      const url = new URL(source?.url);
      if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return [];
      const destination = url.href.replace(/[<>]/g, (char) => encodeURIComponent(char));
      return [`[${index + 1}]: <${destination}>`];
    } catch {
      return [];
    }
  });

  return (
    <div className="answer-markdown">
      <Markdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={["img"]}
        components={{
          a: ({ href, children }) => <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>,
          code: Code,
        }}>
        {`${markup}\n\n${references.join("\n")}`}
      </Markdown>
    </div>
  );
}
