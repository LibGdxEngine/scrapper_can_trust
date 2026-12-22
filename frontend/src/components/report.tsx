import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { isWebUrl } from "@/lib/text";
import styles from "./report.module.css";

const auto = (Tag: "p" | "h1" | "h2" | "h3" | "h4" | "li" | "td" | "th" | "blockquote") =>
  function Block({ children }: { children?: React.ReactNode }) {
    return <Tag dir="auto">{children}</Tag>;
  };

/**
 * An agent's Markdown. Its text comes from the web in part, so raw HTML is
 * shown as the text it is ("<your name>" in a draft stays readable), only http(s) addresses are links, and an image is shown as its
 * description: loading it would tell a stranger's server who is reading.
 */
export function Report({ text }: { text: string }) {
  return (
    <div className={styles.report}>
      <Markdown
        remarkPlugins={[remarkGfm]}
        components={{
          p: auto("p"),
          h1: auto("h1"),
          h2: auto("h2"),
          h3: auto("h3"),
          h4: auto("h4"),
          li: auto("li"),
          td: auto("td"),
          th: auto("th"),
          blockquote: auto("blockquote"),
          table: ({ children }) => (
            <div className={styles.scroll}>
              <table>{children}</table>
            </div>
          ),
          img: ({ alt }) => <span>{alt}</span>,
          a: ({ href, children }) =>
            isWebUrl(href) ? (
              <a href={href} target="_blank" rel="noopener noreferrer nofollow">
                {children}
              </a>
            ) : (
              <span>{children}</span>
            ),
        }}
      >
        {text}
      </Markdown>
    </div>
  );
}
