import type { Metadata } from "next";
import { FileView } from "./view";

export const metadata: Metadata = { title: "File" };

export default function Page() {
  return <FileView />;
}
