import { ScenarioCreateForm } from "@/features/scenarios/scenario-create-form";
import { ScenarioList } from "@/features/scenarios/scenario-list";

const STEPS = [
  ["Scenario", "Plain-language situation and up to five seed documents."],
  ["World", "Entities, relationships, rules and personas, extracted with citations and reviewed by you."],
  ["Run", "Agents with memory act round by round; every decision is inspectable."],
  ["Report", "A cited report, interviews with agents, and paired comparisons."],
] as const;

export default function HomePage() {
  return (
    <div className="space-y-14">
      <section className="grid items-end gap-12 border-b pb-12 lg:grid-cols-[1.25fr_1fr]">
        <div className="space-y-6">
          <p className="eyebrow">Multi-agent scenario simulator</p>
          <h1 className="text-5xl leading-[1.04] font-semibold tracking-tight text-balance">
            Describe a market.
            <br />
            <span className="text-muted-foreground">Watch it respond.</span>
          </h1>
          <p className="text-muted-foreground max-w-xl leading-relaxed">
            SimuFish turns a scenario into a world you approve, then runs agents with long-term
            memory through it. Every action cites the evidence it was decided on.
          </p>
        </div>
        <ol className="grid grid-cols-2 overflow-hidden rounded-lg border">
          {STEPS.map(([title, text], index) => (
            <li
              key={title}
              className="space-y-2 border-b p-5 odd:border-r [&:nth-last-child(-n+2)]:border-b-0"
            >
              <p className="text-muted-foreground font-mono text-[11px]">
                {String(index + 1).padStart(2, "0")}
              </p>
              <p className="text-sm font-semibold">{title}</p>
              <p className="text-muted-foreground text-xs leading-relaxed">{text}</p>
            </li>
          ))}
        </ol>
      </section>
      <ScenarioCreateForm />
      <ScenarioList />
    </div>
  );
}
