import type { Metadata } from "next";
import { ProfilePage } from "./profile";

export const metadata: Metadata = { title: "Your business" };

export default function Page() {
  return <ProfilePage />;
}
