import Link from "next/link";

export default function NotFound() {
  return (
    <main className="stack" style={{ padding: "4rem 1.5rem", maxWidth: "40rem", margin: "0 auto" }}>
      <h1>This page does not exist</h1>
      <p>The address may be mistyped, or the page may have moved.</p>
      <p>
        <Link className="button" href="/">
          Go to Home
        </Link>
      </p>
    </main>
  );
}
