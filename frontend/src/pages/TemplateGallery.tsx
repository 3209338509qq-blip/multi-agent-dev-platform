import { useRef } from "react";
import Icon from "../components/Icon";
import { PRESETS, type Preset } from "../templates/presets";
import "./TemplateGallery.css";

type Featured = Extract<Preset, { flow: readonly string[] }>;

// The drawings are decorative. The visible title, description and ordered
// steps make the same card usable with images disabled or a screen reader.
function Scene({ icon }: { icon: Featured["icon"] }) {
  if (icon === "truck") return (
    <svg viewBox="0 0 272 112" className="template-scene" aria-hidden="true" fill="none"
      stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="193" cy="40" r="30" fill="var(--signal)" stroke="none" opacity=".72" />
      <g opacity=".46">
        <path d="M7 68h39V43h22v-9h24v18m-48 0H17V39h19v13m53-9V16h21v11h20v14M96 22h7M96 28h7"/>
        <path d="M184 70l32-24 6 6 17-10 26 22M173 72l28-18 11 6 21-12 28 23M17 76h239"/>
      </g>
      <path d="M14 91h237M27 96h62m52 3h94m-16 6h22M46 23h23m-30 6h12M152 18h11m51 6h17m-7 5h13"/>
      <path d="M78 36h91v45H78z" fill="var(--surface)" />
      <path d="M173 48h21l17 21v12h-38z" fill="var(--signal)" />
      <path d="M179 53h13l10 13h-23z" fill="var(--surface)"/>
      <path d="M179 71h5m21 4h6M81 74h85M61 59h26m-47 7h23m-9 6h17" />
      <path d="M78 80h135v5H78z" fill="currentColor"/>
      <g strokeWidth="2">
        <path d="M125 42v26m-11-20 22 14m-22 0 22-14m-15-4 4 4 4-4m-8 22 4-4 4 4m-15-5 5-2-1-5m14 0-1 5 5 2"/>
      </g>
      {[96, 112, 193].map(x => <g key={x}><circle cx={x} cy="84" r="8" fill="currentColor"/>
        <circle cx={x} cy="84" r="3.5" fill="var(--surface)" stroke="none"/></g>)}
    </svg>
  );
  return <svg viewBox="0 0 160 108" aria-hidden="true" className="template-scene" fill="none"
    stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
    <circle cx="87" cy="58" r="45" fill="currentColor" fillOpacity=".08" stroke="none" />
    {icon === "train" && <>
      <circle cx="115" cy="27" r="12" fill="#efa64b" stroke="none" />
      <path d="M7 63 45 31l15 12 25-22 45 35 9-7 19 17" opacity=".5" />
      <path d="M10 80h140M28 80v11m25-11v16m25-16v18m25-18v12m25-12v7" opacity=".65"/>
      <path d="M31 46h69q13 0 28 16l7 8q3 5-6 5H31Z" fill="var(--surface)" />
      <path d="M31 66h89l-6-2H31" stroke="var(--signal)" strokeWidth="3" />
      <path d="M101 51h12l11 10h-19zM39 52h13v7H39zm21 0h13v7H60zm21 0h13v7H81z" fill="currentColor" />
      <path d="M12 53h12M6 60h15m-5 12h10"/>
    </>}
    {icon === "ticket" && <g transform="rotate(-13 80 54)">
      <path d="M44 39 123 18l11 44-79 21z" fill="var(--signal)"/>
      <path d="M25 36h106v17a7 7 0 0 0 0 14v17H25V67a7 7 0 0 0 0-14Z" fill="var(--surface)"/>
      <path d="M96 36v48" strokeDasharray="3 4"/>
      <path d="M47 48l4 8 9 1-7 7 2 9-8-5-8 5 2-9-7-7 9-1Z" fill="var(--signal)"/>
      <path d="M66 54h20M66 62h16m-16 8h10m28-20v20m4-20v20m6-20v20m4-20v20"/>
    </g>}
    {icon === "camera" && <>
      <path d="M39 38h16l7-11h32l8 11h21q6 0 6 6v35q0 6-6 6H39q-6 0-6-6V44q0-6 6-6Z" fill="var(--surface)"/>
      <path d="M40 38v-6h11v6m-18 12h96m-96 24h96M70 33h16"/>
      <circle cx="81" cy="61" r="25" fill="var(--surface)"/>
      <circle cx="81" cy="61" r="19" fill="currentColor"/>
      <path d="M68 61a13 13 0 0 1 13-13" stroke="var(--surface)" strokeWidth="3"/>
      <path d="M113 43h8" stroke="var(--signal)" strokeWidth="4"/>
      <path d="M18 29v12m-6-6h12m108-19v18m-9-9h18"/>
    </>}
    {icon === "box" && <>
      <path d="m78 13 47 23v42l-47 23-47-23V36z" fill="var(--surface)"/>
      <path d="m31 36 47 23 47-23-47-23z" fill="currentColor" fillOpacity=".12"/>
      <path d="M78 59v42M31 70l47 23 47-23"/>
      <path d="m53 25 47 23v18l10-5V43L63 20z" fill="var(--signal)"/>
      <path d="m43 49 16 8v12l-16-8zm93 10h13m-11-7h19m-18-7h11M10 51h10m-5-5v10"/>
    </>}
  </svg>;
}

const catalog = PRESETS.map(preset => ({
  preset, text: [preset.name, preset.label, preset.summary, preset.requirement].join(" ").toLowerCase(),
}));

export function matchingTemplates(query: string) {
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return terms.length ? catalog.filter(item => terms.every(term => item.text.includes(term))).map(item => item.preset) : PRESETS;
}

export function TemplateSearch({ query, onChange, onEnter, disabled, autoFocus }: {
  query: string; onChange: (text: string) => void; onEnter: () => void; disabled?: boolean; autoFocus?: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const clear = () => { onChange(""); input.current?.focus(); };
  return <div className="gallery-search">
    <Icon name="search" size={16} />
    <input type="search" aria-label="搜索模板" placeholder="搜索模板、功能或接口" value={query} ref={input}
      disabled={disabled} autoFocus={autoFocus} enterKeyHint="search" onChange={event => onChange(event.target.value)}
      onKeyDown={event => {
        if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
        if (event.key === "Escape" && query) {
          event.preventDefault();
          event.stopPropagation();
          clear();
        }
        // A miss inside the creation form must never submit the project.
        if (event.key === "Enter") { event.preventDefault(); onEnter(); }
      }} />
    {query && <button type="button" aria-label="清空模板搜索" disabled={disabled} onClick={clear}><Icon name="close" size={16} /></button>}
  </div>;
}

export default function TemplateGallery({ hasDraft, onApply, onPreview, query, setQuery, returning }: {
  hasDraft: boolean; onApply: (preset: Preset) => void; onPreview: (preset: Preset) => void;
  query: string; setQuery: (query: string) => void; returning: boolean;
}) {
  const matches = matchingTemplates(query);
  return <section className="first-project" aria-label="从模板开始">
    <div className="gallery-heading">
      <div>
        <h2>{hasDraft ? "继续编辑草稿，或选择模板" : "从模板开始"}</h2>
        <p>点选模板填入需求。也可以先演练，预览不会创建项目或调用模型。</p>
      </div>
      <TemplateSearch query={query} onChange={setQuery} autoFocus={returning}
        onEnter={() => { if (matches.length) onPreview(matches[0]); }} />
    </div>
    <div className="gallery-result" role="status">
      {query.trim() && (matches.length
        ? `找到 ${matches.length} 个模板，按回车预览第一个。`
        : "没有匹配的模板。试试删除一个关键词，或直接新建项目。")}
    </div>
    <div className="template-grid" data-count={matches.length}>
      {matches.map(preset => {
        const featured = "flow" in preset;
        return <article key={preset.label} data-template={preset.icon} className={featured ? "featured-preset" : undefined}>
          <button type="button" className="template-choice" onClick={() => onApply(preset)}>
            <Icon name={preset.icon} size={20} />
            <strong>{preset.label}</strong>
            <span>{preset.summary}</span>
            {preset.icon === "truck" && <svg className="dispatch-route" viewBox="0 0 290 76" aria-hidden="true"
              stroke="currentColor" strokeWidth="1.8" fill="none" strokeLinecap="round">
              <path strokeDasharray="3 5" opacity=".7" d="M8 44H36C71 44 60 19 93 19H133C174 19 154 56 192 56H236C261 56 251 33 281 33" />
              {[[36,44],[105,19],[192,56],[268,35]].map(([x,y], i) =>
                <g key={x}><circle cx={x} cy={y} r="7" fill={i === 3 ? "var(--signal)" : "var(--surface)"}/>
                  <circle cx={x} cy={y} r="2.5" fill="currentColor" stroke="none"/></g>)}
            </svg>}
            {featured ? <Scene icon={preset.icon} /> : <Icon name="arrow" />}
          </button>
          {featured && <div className="preset-footer">
            <ol className="preset-flow">
              {preset.flow.map(label => <li key={label}>{label}</li>)}
            </ol>
            <button type="button" className="rehearse" aria-label={"先演练 · " + preset.name.split(" · ")[0]}
              onClick={() => onPreview(preset)}>先演练 <Icon name="arrow" size={14} /></button>
          </div>}
        </article>;
      })}
    </div>
  </section>;
}
