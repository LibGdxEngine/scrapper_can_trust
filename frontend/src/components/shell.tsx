"use client";

import { FileText, House, ListChecks, Store, Users } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { SWRConfig, useSWRConfig } from "swr";
import { ApiError, send, SESSION, useAction, useApi } from "@/lib/api";
import type { Session, User } from "@/lib/types";
import { Refusal } from "./feedback";
import styles from "./shell.module.css";

const PAGES = [
  { href: "/", label: "Home", icon: House },
  { href: "/goals/", label: "Goals", icon: ListChecks },
  { href: "/leads/", label: "Leads", icon: Users },
  { href: "/files/", label: "Files", icon: FileText },
  { href: "/profile/", label: "Business", icon: Store },
];

/** The navigation around every page of a logged-in user; without a session it leads to the login page. */
export function Shell({ children }: { children: ReactNode }) {
  const { mutate } = useSWRConfig();
  return (
    <SWRConfig
      value={{
        // A session that ended while a page was open: read it again, and the frame below leaves for /login.
        onError: (error) => {
          if (error instanceof ApiError && error.status === 401) void mutate(SESSION);
        },
        shouldRetryOnError: (error) => !(error instanceof ApiError) || error.status === 0 || error.status >= 500,
      }}
    >
      <Frame>{children}</Frame>
    </SWRConfig>
  );
}

function Frame({ children }: { children: ReactNode }) {
  const router = useRouter();
  const { data: session, error } = useApi<Session>(SESSION);
  const signedOut = session !== undefined && session.user === null;

  useEffect(() => {
    if (signedOut) router.replace("/login/");
  }, [signedOut, router]);

  if (!session?.user) {
    return <main className={styles.waiting}>{error ? <Refusal error={error} /> : null}</main>;
  }
  return <Account user={session.user}>{children}</Account>;
}

function Account({ user, children }: { user: User; children: ReactNode }) {
  const path = usePathname();
  const logout = useAction();
  // Another tab can log in to another account, and the next read of the session then
  // brings that account's token. What is typed or shown here belongs to the first
  // one: take it off the page at once and start again.
  const [owner] = useState(user.email);
  const changed = owner !== user.email;

  useEffect(() => {
    if (changed) window.location.reload();
  }, [changed]);

  if (changed) return <main className={styles.waiting} />;

  return (
    <div className={styles.frame}>
      <a className={styles.skip} href="#content">
        Skip to content
      </a>
      <header className={styles.rail}>
        <Link href="/" className={styles.name}>
          Marketing agents
        </Link>
        <nav className={styles.nav} aria-label="Main">
          {PAGES.map(({ href, label, icon: Icon }) => {
            const active = href === "/" ? path === "/" || path.startsWith("/run") : path.startsWith(href.slice(0, -1));
            return (
              <Link key={href} href={href} aria-current={active ? "page" : undefined}>
                <Icon size={20} strokeWidth={1.8} aria-hidden="true" />
                {label}
              </Link>
            );
          })}
        </nav>
        <div className={styles.account}>
          <span className={styles.email} title={user.email}>
            {user.email}
          </span>
          <button
            type="button"
            className="link-button"
            disabled={logout.busy}
            onClick={() =>
              // A full page load, so nothing of this account stays in the page's memory.
              logout.run(async () => {
                await send("/api/logout");
                // eslint-disable-next-line @next/next/no-location-assign-relative-destination
                window.location.assign("/login/");
              })
            }
          >
            Log out
          </button>
          <Refusal error={logout.error} />
        </div>
      </header>
      <main id="content" className={styles.main}>
        {children}
        <p className={styles.caution}>
          Research and drafts are written by AI from public web sources. Check the facts, prices and claims before you rely on
          them or publish them.
        </p>
      </main>
    </div>
  );
}
