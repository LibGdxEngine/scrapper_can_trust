import type { Metadata } from "next";
import { LeadsPage } from "./leads";

export const metadata: Metadata = { title: "Leads" };

export default function Page() {
  return <LeadsPage />;
}
