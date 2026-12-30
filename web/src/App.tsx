import { useEffect, useState } from "react";
import { Icon } from "./Art";
import { isPages } from "./api";
import { Lab } from "./Lab";
import { Sessions } from "./Sessions";
import Consent from "./Consent";
import { repo, site } from "./Shared";

const navigation = [
  ["lab", "lab", "任务推演"],
  ["consent", "fork", "授权实验"],
  ["replay", "logs", "对话回放"],
  ["live", "live", "实时沙箱"],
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
    document.title = navigation.find(([tab]) => tab === screen)?.[2] + " · CartPact";
  }, [screen]);
  return (
    <>
      <header className="mast">
        <div className="shell">
          <a className="brand" href="#lab">
            <img alt="" width="34" height="34" src={import.meta.env.BASE_URL + "logo.svg"} />
            CartPact
          </a>
          <nav aria-label="主导航">
            {navigation.map(([key, icon, label]) => (
              <a key={key} aria-current={screen === key ? "page" : undefined} href={"#" + key}>
                <Icon name={icon} size={17} />
                {label}
              </a>
            ))}
          </nav>
          <div className="utilities">
            <a href={site} target="_blank" rel="noreferrer">
              <Icon name="report" size={15} />
              评测报告
              <Icon name="out" size={14} />
            </a>
            <a href={repo} target="_blank" rel="noreferrer">
              <Icon name="code" size={18} />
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
