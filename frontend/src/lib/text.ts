// How stored values become text on the page. The server sends values as stored;
// nothing here builds markup, React escapes everything.

export type Token = { text: string; ltr: boolean };

const RTL = String.raw`\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF`; // Hebrew and Arabic, with their marks and digits
const LETTER = String.raw`(?![${RTL}])\p{L}`;
// The limits here and in the e-mail address keep a long row of dots from being read again
// from every dot, which would stop the page for seconds.
const HAS_LETTER = String.raw`(?=[^\s${RTL}]{0,100}?${LETTER})`;

// What a phrase starts with: its first word with a Latin letter, or an address.
const START = [
  String.raw`https?:\/\/[^\s<>"']+`, // a URL
  String.raw`[\p{L}\p{N}_.+-]{1,64}@[\p{L}\p{N}_-]+(?:\.[\p{L}\p{N}_-]+)+`, // an e-mail address
  String.raw`${HAS_LETTER}(?![${RTL}])[\p{L}\p{N}@#+]`, // a word, or a record's key
].join("|");

// What must keep left-to-right order inside Arabic text. A phrase is taken whole: with
// only a part of it set apart, the parts change places, and "Al-Nour Cafe" is read as
// "Cafe Al-Nour".
const PHRASE = String.raw`(?:${START})(?:[^\n()\[\]${RTL}]*(?![${RTL}])[\p{L}\p{N}\/=%])?`;
// Not set apart: a phrase that starts with a letter and has a bracket in it. The browser puts
// these in order itself, and keeps a pair together when it closes in the Arabic part ("Latte (50 جنيه)").
const BRACKETS = String.raw`(${LETTER}[^\n()\[\]${RTL}]*[()\[\]][^\n${RTL}]*)`;
// A phone number counts as one, with its area code in brackets. A number does not take the start of a word ("10 7-Eleven").
const NUMBER = String.raw`(?:\(\+?\d{1,4}\) ?)?\+?\d(?:[\d ().,\/-]*\d)?(?!${HAS_LETTER})`;
const LTR_TOKEN = new RegExp(`${BRACKETS}|${PHRASE}|${NUMBER}`, "gu");
const RIGHT_TO_LEFT = new RegExp(`[${RTL}]`);

export function tokens(text: string): Token[] {
  // Nothing in it reads right to left: one piece, with its final full stop.
  if (!RIGHT_TO_LEFT.test(text)) return text ? [{ text, ltr: /[\p{L}\p{N}]/u.test(text) }] : [];
  const found: Token[] = [];
  let last = 0;
  for (const match of text.matchAll(LTR_TOKEN)) {
    if (match.index > last) found.push({ text: text.slice(last, match.index), ltr: false });
    found.push({ text: match[0], ltr: match[1] === undefined });
    last = match.index + match[0].length;
  }
  if (last < text.length) found.push({ text: text.slice(last), ltr: false });
  return found;
}

/** One value of a record as plain text: lists joined with "; ", objects as "key: value". */
export function cell(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (Array.isArray(value)) return value.map(cell).join("; ");
  if (typeof value === "object") {
    return Object.entries(value)
      .map(([key, entry]) => `${key}: ${cell(entry)}`)
      .join(", ");
  }
  return String(value);
}

export function isEmpty(value: unknown): boolean {
  return value === null || value === undefined || value === "" || (Array.isArray(value) && value.length === 0);
}

/** Only http(s) addresses become links: a scraped `javascript:` address must stay text. */
export function isWebUrl(value: unknown): value is string {
  return typeof value === "string" && /^https?:\/\//i.test(value);
}

/** The site an address belongs to, or the address itself. `URL.parse` is too new for some browsers. */
export function siteOf(address: string): string {
  try {
    return new URL(address).hostname;
  } catch {
    return address;
  }
}

const NAMES: Record<string, string> = {
  whatsapp: "WhatsApp",
  linkedin: "LinkedIn",
  tiktok: "TikTok",
  email_generic: "Email",
  phone_business: "Phone",
  whatsapp_business: "WhatsApp",
};

/** A stored name as words: "why_fit" -> "Why fit", "linkedin" -> "LinkedIn". */
export function humanise(name: string): string {
  if (NAMES[name]) return NAMES[name];
  const words = name.replaceAll("_", " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** A lead's contact, stored as "<type>: <value>", as [type, value]. */
export function contactParts(contact: string): [string, string] {
  const end = contact.indexOf(": ");
  return end < 0 ? ["", contact] : [humanise(contact.slice(0, end)), contact.slice(end + 2)];
}

/** A check that failed, with its name in words: "MinItems: 2 of 3" -> "Min items: 2 of 3". */
export function checkText(text: string): string {
  return text.replace(/^[A-Z][A-Za-z]*/, (name) => humanise(name.replace(/(?<=[a-z])[A-Z]/g, (letter) => `_${letter.toLowerCase()}`)));
}

/** A question and what explains it: "Send 2? This is a dry run." -> ["Send 2?", "This is a dry run."]. */
export function splitQuestion(text: string): [string, string] {
  const end = text.search(/[?؟]\s/);
  return end < 0 ? [text, ""] : [text.slice(0, end + 1), text.slice(end + 2)];
}

export function money(usd: number): string {
  return `$${usd.toFixed(2)}`;
}

/** What a goal does, in one line: its description up to the first full stop or colon. */
export function shortDescription(text: string): string {
  const end = text.search(/[.:]\s/);
  return end < 0 ? text : `${text.slice(0, end)}.`;
}

export function ago(seconds: number, now: number = Date.now()): string {
  const minutes = Math.round((now / 1000 - seconds) / 60);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 24 * 60) return `${Math.round(minutes / 60)} h ago`;
  return new Date(seconds * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}
