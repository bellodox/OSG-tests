/- Kernel-level check that theorems prove goals, without parsing or elaborating any text that a proof module could influence.
   usage: lean --run osg_kernel_check.lean STMT_MODULE PROOF_MODULES PAIRS_FILE
   STMT_MODULE   a module compiled from the task's statements alone (it imports only trusted modules, never a proof module);
   PROOF_MODULES comma-separated modules that hold the theorems (imported as data);
   PAIRS_FILE    lines "GOAL THEOREM": GOAL is a Prop defined in STMT_MODULE, THEOREM a constant of a proof module.
   For each line the program adds `theorem osgTaskCheck : GOAL := THEOREM` to the kernel directly and lists the axioms it uses.
   Macros, notation, syntax or elaborators in the proof modules are never run here, so they cannot change what a goal says.
   Output, one line per pair: "OSG_KERNEL_OK GOAL THEOREM [axiom, ...]" or "OSG_KERNEL_REJECTED GOAL THEOREM reason". -/
import Lean
open Lean

def main (args : List String) : IO UInt32 := do
  let [stmtMod, proofMods, pairsFile] := args | throw (IO.userError "need 3 arguments")
  initSearchPath (← findSysroot)
  let imports := (#[stmtMod] ++ (proofMods.splitOn ",").toArray).map fun m => ({ module := m.toName } : Import)
  let env ← importModules imports {} 0
  let mut bad := 0
  for line in (← IO.FS.readFile pairsFile).splitOn "\n" do
    let line := line.trimAscii.toString
    if line.isEmpty then continue
    let [goal, thm] := line.splitOn " " | do IO.println s!"OSG_KERNEL_REJECTED {line} bad line"; bad := bad + 1; continue
    let some gi := env.find? goal.toName | do IO.println s!"OSG_KERNEL_REJECTED {goal} {thm} goal not found"; bad := bad + 1; continue
    let some ti := env.find? thm.toName | do IO.println s!"OSG_KERNEL_REJECTED {goal} {thm} theorem not found"; bad := bad + 1; continue
    unless gi.levelParams.isEmpty && ti.levelParams.isEmpty && gi.type.isProp do
      IO.println s!"OSG_KERNEL_REJECTED {goal} {thm} goal must be a closed Prop"; bad := bad + 1; continue
    let d := Declaration.thmDecl { name := `osgTaskCheck, levelParams := [], type := mkConst goal.toName, value := mkConst thm.toName }
    match env.addDeclCore 0 100000 d none with
    | .error _ => IO.println s!"OSG_KERNEL_REJECTED {goal} {thm} kernel rejected the term"; bad := bad + 1
    | .ok env' =>
      let (axs, _) ← ((collectAxioms `osgTaskCheck : CoreM (Array Name)).toIO { fileName := "<osg>", fileMap := default } { env := env' })
      IO.println s!"OSG_KERNEL_OK {goal} {thm} [{", ".intercalate (axs.toList.map toString)}]"
  return (if bad == 0 then 0 else 1)
