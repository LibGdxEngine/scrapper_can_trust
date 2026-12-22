"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, type ReactNode } from "react";

/** A page whose subject is in the address (`?id=12`). The pages are static files, so there is no `/run/12`. */
export function WithParam({ name, children }: { name: string; children: (value: string) => ReactNode }) {
  return (
    <Suspense>
      <Reader name={name}>{children}</Reader>
    </Suspense>
  );
}

function Reader({ name, children }: { name: string; children: (value: string) => ReactNode }) {
  return children(useSearchParams().get(name) ?? "");
}
