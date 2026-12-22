"use client";

import Link from "next/link";
import { Loading } from "@/components/feedback";
import { FileList } from "@/components/file-list";
import { useApi } from "@/lib/api";
import type { Overview } from "@/lib/types";

export function FilesPage() {
  const { data, error } = useApi<Overview>("/api/overview");
  if (!data) return <Loading error={error} />;
  return (
    <div className="stack loose">
      <header className="stack">
        <h1>Files</h1>
        <p className="measure">
          Reports and drafts from your market research and content runs. A new research run replaces the research reports. Results
          of a goal are on its own run page.
        </p>
      </header>
      {data.files.length > 0 ? (
        <FileList files={data.files} />
      ) : (
        <p className="muted">
          No files yet. Start a run on <Link href="/">Home</Link>, and its report appears here.
        </p>
      )}
    </div>
  );
}
