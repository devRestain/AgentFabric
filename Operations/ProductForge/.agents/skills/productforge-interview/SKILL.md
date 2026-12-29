---
name: productforge-interview
description: Talk through an open product question with the owner and record the resulting decision story or approval.
---

# ProductForge Interview

Follow the Director SOUL, `SPEC.md` §§3–4 and `spec-git`. Use `PY`, `PW` and
`PROJECT` from `productforge-mode`; `P="$PW/$PROJECT"`.

1. **Talk.** Read the relevant stories and Outline. Ask one useful question at
   a time; show real options, trade-offs and your recommendation. If a question
   stops work, record it as a blocking waiting story while it is open. If Work
   runs, follow `productforge-spec` §4 and hold the words outside the checkout.
2. **Show.** Show one story exactly as you would write it: the situation, any
   question, each verbatim owner message, the resulting decision and any work
   to carry out. Do not put your own paraphrase, assumed assent or inferred words
   in the owner's mouth. Wait for confirmation; then record only words the
   owner actually gave as such. Supply JSON with `title`, `status`, `situation`
   and, as needed, `question`, `words` (an array of separate messages),
   `decision`, `tasks` (Markdown numbered list), `features` and `blocking`.
3. **Record.** Use `productforge.records`, not handwritten front matter. For
   the first request use `결정-000`; for an answer reuse the question's number.
   `next` prints both next numbers. The CLI shows and writes the same format:

   ```sh
   "$PY" -m productforge.records "$P" next
   "$PY" -m productforge.records "$P" story "$DECISION" "$STORY_JSON" --show
   "$PY" -m productforge.records "$P" story "$DECISION" "$STORY_JSON"
   ```

   Pure go-ahead, park, resume and whole-Outline approval are table entries,
   not stories. For the last, show the committed Outline and run `specs check`
   before asking. Save just the exact response in a UTF-8 file:

   ```sh
   "$PY" -m productforge.records "$P" approval "$APPROVAL" "$WHAT" "$WORDS_FILE"
   ```

   Use `결정` for product choices, not instructions to edit the spec; put
   those instructions in `할 일`.
   If a new story changes an earlier one, name it in the situation and run
   `records "$P" replace "$OLD" "$DECISION" [--part "$PART"]` to annotate it.
   To replace a choice under `대신 정한 것`, put `I-<c>-<n> 대신 <replacement>` in a task.
   For a few Outline sentences, use fenced `old` and `new` pairs under the
   story's tasks. Commit the story, run `outline_change show "$P" "$DECISION"`,
   show that whole output, and apply with `--digest` and the exact numbered
   approval via `--answer`. For a larger change record the reopening task
   `개요 다시 조정`; attach the slice plan or abandonment block only as specified
   in `SPEC.md` §4. Finish with `spec-git` step 2 and derive mode again.
