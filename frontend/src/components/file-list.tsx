import Link from "next/link";
import styles from "./file-list.module.css";

const folderOf = (file: string) => file.slice(0, file.lastIndexOf("/"));

/** Reports and drafts, grouped by the folder they are in. */
export function FileList({ files }: { files: string[] }) {
  const folders = [...new Set(files.map(folderOf))];
  return (
    <div className="stack">
      {folders.map((folder) => (
        <section key={folder} className={styles.folder}>
          <h3>{folder}</h3>
          <ul className={styles.files}>
            {files
              .filter((file) => folderOf(file) === folder)
              .map((file) => (
                <li key={file}>
                  <Link className="breaks" href={`/files/view/?path=${encodeURIComponent(file)}`}>
                    {file.slice(file.lastIndexOf("/") + 1)}
                  </Link>
                </li>
              ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
