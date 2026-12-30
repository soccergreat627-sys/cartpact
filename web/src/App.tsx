import { useEffect, useState } from "react";

import { isPages } from "./api";
import { Lab } from "./Lab";
import { Sessions } from "./Sessions";
import Consent from "./Consent";
import { repo, site } from "./Shared";

const navigation = [
  ["lab", "订单流程"],
  ["consent", "确认与撤回"],
  ["replay", "对话回放"],
  ["live", "实时沙箱"],
] as const;
function locationTab() {
  const hash = window.location.hash.slice(1);
  return navigation.find(([tab]) => tab === hash)?.[0] ?? "lab";
}
export default function App() {
  const [screen, show] = useState(locationTab);
  useEffect(() => {
    const change = () => {
      show(locationTab());
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  useEffect(() => {
    document.title = navigation.find(([tab]) => tab === screen)?.[1] + " · CartPact";
  }, [screen]);
  return (
    <>
      <header className="mast">
        <div className="shell">
          <a className="brand" href="#lab">
            <img alt="" width="29" height="29" src={import.meta.env.BASE_URL + "logo.svg"} />
            CartPact <span className="brand-note">电商客服 Agent</span>
          </a>
          <nav aria-label="主导航">
            {navigation.map(([key, label]) => (
              <a key={key} aria-current={screen === key ? "page" : undefined} href={"#" + key}>
                {label}
              </a>
            ))}
          </nav>
          <div className="utilities">
            <a href={site} target="_blank" rel="noreferrer">
              评测报告
            </a>
            <a href={repo} target="_blank" rel="noreferrer">
              GitHub
            </a>
          </div>
        </div>
      </header>
      <div hidden={screen !== "lab"}>
        <Lab enabled={screen === "lab"} />
      </div>
      <div hidden={screen !== "consent"}>
        <Consent
          live={() => {
            window.location.hash = "live";
          }}
        />
      </div>
      <Sessions screen={screen} />
      <footer className="shell">
        <span>
          CartPact <i>/</i> {isPages ? "在线演示" : "本地控制台"}
        </span>
        <a href={repo + "/blob/main/PROVENANCE.md"} target="_blank" rel="noreferrer">
          项目来源与改动
        </a>
      </footer>
    </>
  );
}
