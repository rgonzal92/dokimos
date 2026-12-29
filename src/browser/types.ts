import type * as v from "valibot";
import type { act, outcome, reset, snapshot } from "../core/models.ts";
import type { connectMap } from "../store/db.ts";

export type Act = v.InferOutput<typeof act>;
export type Step = Act["steps"][number];
export type PointerGate = (phase: "hover" | "click") => boolean;
export type Snapshot = v.InferOutput<typeof snapshot>;
export type Reset = v.InferOutput<typeof reset>;
export type Command = Act | Snapshot | Reset;
export type Outcome = v.InferOutput<typeof outcome>;
export type StepResult = NonNullable<Outcome["result"]>;
export type MapDb = ReturnType<typeof connectMap>;
