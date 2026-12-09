import { ScenarioCreateForm } from "@/features/scenarios/scenario-create-form";
import { ScenarioList } from "@/features/scenarios/scenario-list";
import { SystemStatus } from "@/features/system/system-status";

export default function HomePage() {
  return (
    <div className="space-y-8">
      <section className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Scenarios</h1>
        <p className="text-muted-foreground text-sm">
          A scenario is the raw input a world is built from: building one extracts
          entities, relationships, rules and personas for you to review. Open a scenario
          to see the worlds already approved from it.
        </p>
      </section>
      <SystemStatus />
      <ScenarioCreateForm />
      <ScenarioList />
    </div>
  );
}
