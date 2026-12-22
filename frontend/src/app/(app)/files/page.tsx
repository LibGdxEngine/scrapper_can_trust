import type { Metadata } from "next";
import { FilesPage } from "./files";

export const metadata: Metadata = { title: "Files" };

export default function Page() {
  return <FilesPage />;
}
