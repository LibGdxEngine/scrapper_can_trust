import type { Metadata } from "next";
import { AgentRunPage } from "./agent-run";

export const metadata: Metadata = { title: "Run" };

export default function Page() {
  return <AgentRunPage />;
}
