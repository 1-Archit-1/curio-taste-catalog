import { NavLink, Outlet } from "react-router";
import { useAuth } from "../auth/useAuth";
import styles from "./Layout.module.css";

const TABS = [
  { to: "/catalogs", label: "Catalogs" },
  { to: "/sources", label: "Taste Sources" },
  { to: "/settings", label: "Settings" },
  { to: "/how-it-works", label: "How it works" },
];

export function Layout() {
  const { user, logout } = useAuth();

  return (
    <div className="container">
      <header className={styles.header}>
        <h1 className={styles.title}>
          <span className={styles.mark} aria-hidden="true" />
          Curio
        </h1>
        {user && (
          <div className={styles.userBar}>
            <span>{user.username}</span>
            <button className="btn" type="button" onClick={() => void logout()}>
              Sign out
            </button>
          </div>
        )}
      </header>

      <main>
        <nav className={styles.tabs} aria-label="Control plane sections">
          {TABS.map((tab) => (
            <NavLink
              key={tab.to}
              to={tab.to}
              className={({ isActive }) =>
                isActive ? `${styles.tab} ${styles.tabActive}` : styles.tab
              }
            >
              {tab.label}
            </NavLink>
          ))}
        </nav>
        <Outlet />
      </main>
    </div>
  );
}
