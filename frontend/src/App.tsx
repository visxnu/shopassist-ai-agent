import { useEffect, useState } from "react";
import { Admin } from "./components/Admin";
import { Chat } from "./components/Chat";

type Page = "chat" | "admin";
const pageFromHash = (): Page => (window.location.hash === "#/admin" ? "admin" : "chat");

export default function App() {
  const [page, setPage] = useState<Page>(pageFromHash);

  useEffect(() => {
    const onHash = () => setPage(pageFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  return (
    <>
      <header className="topbar">
        <div className="brand">
          <span className="logo" aria-hidden>◆</span>
          <span>ShopAssist</span>
          <span className="muted small tagline">AI support agent with guardrails</span>
        </div>
        <nav>
          <a href="#/" className={page === "chat" ? "active" : ""}>Customer chat</a>
          <a href="#/admin" className={page === "admin" ? "active" : ""}>Admin dashboard</a>
        </nav>
      </header>
      <main>{page === "chat" ? <Chat /> : <Admin />}</main>
    </>
  );
}
