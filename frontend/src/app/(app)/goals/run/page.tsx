import type { Metadata } from "next";
import { GoalRunPage } from "./goal-run";

export const metadata: Metadata = { title: "Goal run" };

export default function Page() {
  return <GoalRunPage />;
}
