<!-- factory-template: prompts/reviewer@1 -->
$role

Task $task_id: $task_title
Commit $commit, base $base_commit.
Approved design: $design_snapshot (read this snapshot, not $design, which may have changed).

$change

Requirements (evidence paths are relative to $evidence_root):
$requirements

Other recorded evidence you may cite:$other_evidence$integration$instructions$deferred$open_findings

$language_note$provider_note

Report: save this JSON as $report_path
(or outside the repository if you cannot), then run
swfactory task review-complete $task_id --review $review_id --file <path> --json
If that fails, end your turn: swfactory delivers the saved file.
{"commit": "$commit", "verdict": "pass|fail",
 "findings": [{"severity": "blocker|major|minor", "kind": "quality|conformance|rule", "problem": "...", "file": "...", "line": 1, "fix": "..."}],
 "coverage": {"AC-01": {"status": "satisfied|violated|unverified|not_applicable", "evidence": ["<reference above>"], "note": "..."}},
 "finding_status": {"<earlier id>": {"status": "resolved|unresolved|partial|disputed", "reason": "..."}},
 "diagnosis": "on a fail, why"}
coverage has every requirement above and no other; a satisfied AC cites its own evidence. findings holds new ones only.
