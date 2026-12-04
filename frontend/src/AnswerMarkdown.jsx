import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

const codeSegment = /(```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]+`)/g;

export default function AnswerMarkdown({ content }) {
  const markup = content.split(codeSegment).map((segment, index) => {
    if (index % 2) return segment;
    return segment
      .replace(/\\\*\\\*([^*\n]+)\\\*\\\*/g, "**$1**")
      .replace(/^(\s*)\\(?=#{1,6} |[-+] )/gm, "$1");
  }).join("");

  return (
    <div className="answer-markdown">
      <Markdown remarkPlugins={[remarkGfm]} skipHtml>
        {markup}
      </Markdown>
    </div>
  );
}
