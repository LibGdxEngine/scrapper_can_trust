import type { Metadata } from "next";
import { StartPage } from "./start";

export const metadata: Metadata = { title: "Set up a goal" };

export default function Page() {
  return <StartPage />;
}
