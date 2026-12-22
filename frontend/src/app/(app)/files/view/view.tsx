"use client";

import Link from "next/link";
import { Loading } from "@/components/feedback";
import { Report } from "@/components/report";
import { useApi } from "@/lib/api";
import { WithParam } from "@/lib/params";

export function FileView() {
  return <WithParam name="path">{(path) => <File key={path} path={path} />}</WithParam>;
}

function File({ path }: { path: string }) {
  const query = `path=${encodeURIComponent(path)}`;
  const { data, error } = useApi<{ path: string; text: string }>(`/api/files?${query}`);
  return (
    <div className="stack loose">
      <header className="stack">
        <p>
          <Link href="/files/">All files</Link>
        </p>
        <div className="row spread">
          <h1 className="breaks">{path}</h1>
          {data && (
            <a className="button plain" href={`/api/files/download?${query}`} download>
              Download
            </a>
          )}
        </div>
      </header>
      {data ? <Report text={data.text} /> : <Loading error={error} />}
    </div>
  );
}
