import { cell, isWebUrl, tokens } from "@/lib/text";

/** Text with every address and number kept in left-to-right order, for right-to-left output. */
export function Bidi({ text }: { text: string }) {
  return tokens(text).map((token, index) =>
    token.ltr ? (
      <bdi key={index} dir="ltr">
        {token.text}
      </bdi>
    ) : (
      token.text
    ),
  );
}

/** An address found on the web, as a link that gives nothing away about this service. */
export function WebLink({ href, children }: { href: string; children?: string }) {
  return (
    <a className="breaks" href={href} target="_blank" rel="noopener noreferrer nofollow">
      <bdi dir="ltr">{children ?? href}</bdi>
    </a>
  );
}

/** One stored value: a link, a list, or text. */
export function Value({ value }: { value: unknown }) {
  if (isWebUrl(value)) return <WebLink href={value} />;
  if (Array.isArray(value) && value.some((entry) => typeof entry === "object" || isWebUrl(entry))) {
    return (
      <ul>
        {value.map((entry, index) => (
          <li key={index}>
            <Value value={entry} />
          </li>
        ))}
      </ul>
    );
  }
  return (
    <span className="prewrap breaks">
      <Bidi text={cell(value)} />
    </span>
  );
}
