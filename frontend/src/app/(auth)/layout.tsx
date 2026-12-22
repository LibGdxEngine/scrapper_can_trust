import type { ReactNode } from "react";
import styles from "./auth.module.css";

export default function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className={styles.page}>
      <main className={styles.form}>
        <p className={styles.name}>Marketing agents</p>
        {children}
      </main>
      <aside className={styles.pitch}>
        <p>Hand off the research, the messages and the posts.</p>
        <p>
          <span className={styles.stroke}>You approve what goes out.</span>
        </p>
      </aside>
    </div>
  );
}
