import type { Metadata } from "next";
import { GoalsPage } from "./goals";

export const metadata: Metadata = { title: "Goals" };

export default function Page() {
  return <GoalsPage />;
}
