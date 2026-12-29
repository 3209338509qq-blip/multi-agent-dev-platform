import { useLayoutEffect, useRef } from "react";
import { spring } from "motion";
import { animate } from "motion/mini";
import { usePrefersReducedMotion } from "@number-flow/react";
import Icon from "../components/Icon";
import { projectViews, type ProjectView } from "../useHashRoute";
import "./ProjectNavigation.css";

type Props = {
  onView: (view: ProjectView) => void;
  inspection: number;
  view: ProjectView;
  filesDirty: boolean;
  children: React.ReactNode;
};

export default function ProjectNavigation({ onView, view, inspection, filesDirty, children }: Props) {
  const content = useRef<HTMLDivElement>(null);
  const indicator = useRef<HTMLSpanElement>(null);
  const reducedMotion = usePrefersReducedMotion();
  const previous = useRef<{ view: ProjectView; inspection: number } | null>(null);
  const jump = () => content.current?.scrollIntoView({ block: "start" });

  useLayoutEffect(() => {
    const bar = indicator.current;
    const target = bar?.parentElement?.querySelector<HTMLButtonElement>('[aria-current="page"]');
    if (!bar || !target) return;
    // The grid owns the resting position, including after a resize. Only
    // animate the horizontal delta, since jump() can also move the sticky nav.
    const column = projectViews.findIndex(item => item.id === view) + 1;
    const move = !reducedMotion && !!bar.style.gridColumnStart && bar.style.gridColumnStart !== String(column);
    const from = move ? bar.getBoundingClientRect() : null;
    const to = move ? target.getBoundingClientRect() : null;
    bar.style.gridColumn = `${column} / ${column + 1}`;
    bar.style.transform = "";
    if (!from || !to || !to.width) return;
    const slide = animate(bar, {
      transform: [`translateX(${from.left - to.left}px) scaleX(${from.width / to.width})`, "none"],
    }, { type: spring, stiffness: 620, damping: 43, mass: 0.84 });
    // Stop at the visible position so a second tap can reverse the slide.
    return () => slide.stop();
  }, [view, reducedMotion]);

  useLayoutEffect(() => {
    if (previous.current?.view === view && previous.current.inspection === inspection) return;
    // Keep the project brief in view on first open. On deep links and Back,
    // align the normal-flow container, not the sticky bar's current position.
    if (previous.current || view !== "tasks") {
      content.current?.querySelector<HTMLButtonElement>('[aria-current="page"]')?.focus({ preventScroll: true });
      jump();
    }
    previous.current = { view, inspection };
  }, [view, inspection]);

  return (
    <div className="page-stack project-content" ref={content}>
      <nav className="work-views" aria-label="项目视图">
        <span className="view-indicator" ref={indicator} aria-hidden="true" />
        {projectViews.map(item => (
          <button key={item.id} type="button" aria-label={item.label}
            aria-pressed={view === item.id} aria-current={view === item.id ? "page" : undefined}
            onClick={() => view === item.id ? jump() : onView(item.id)}>
            <Icon name={item.icon} />
            <span className="view-full">{item.label}</span><span className="view-short">{item.short}</span>
            {item.id === "files" && filesDirty && <i className="view-unsaved" title="有未保存的文件" />}
          </button>
        ))}
        <button type="button" aria-label="回到项目顶部" title="回到项目顶部" className="view-top"
          onClick={() => {
            document.getElementById("project-title")?.focus({ preventScroll: true });
            window.scrollTo({ top: 0 });
          }}>
          <Icon name="arrow" />
        </button>
      </nav>
      {children}
    </div>
  );
}
