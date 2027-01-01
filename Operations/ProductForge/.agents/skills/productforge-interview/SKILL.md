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
   and, as needed, `question`, `words` (an array of separate messages), `agent_words` (the same for an
   orchestrating agent, each beginning `에이전트 orchestrator: `; `SPEC.md` §3),
   `decision`, `tasks` (Markdown numbered list), `features` and `blocking`.
3. **Record.** Use `productforge.records`, not handwritten front matter. For
   the first request use `결정-000`; for an answer reuse the question's number.
   `next` prints both next numbers. The CLI shows and writes the same format:

   ```sh
   "$PY" -m productforge.records "$P" next
   "$PY" -m productforge.records "$P" story "$DECISION" "$STORY_JSON" --show
   "$PY" -m productforge.records "$P" story "$DECISION" "$STORY_JSON"
   ```

   An agent's request needs no second confirmation when it already states the whole story.
   Questions, sentence changes and whole-Outline approvals still need the owner's own words in this conversation.

   Pure go-ahead, park, resume and whole-Outline approval are table entries,
   not stories. An agent's go-ahead, park or resume keeps its prefix in the row. For the last, show the committed Outline and run `specs check`
   before asking. Save just the exact response in a UTF-8 file:

   ```sh
   "$PY" -m productforge.records "$P" approval "$APPROVAL" "$WHAT" "$WORDS_FILE"
   ```

   Use `결정` for product choices, not instructions to edit the spec; put
   those instructions in `할 일`. Name the features of an
   item that must be done in certain features (`SPEC.md` §4 has the form and its effect).
   If a new story changes an earlier one, name it in the situation and run
   `records "$P" replace "$OLD" "$DECISION" [--part "$PART"]` to annotate it;
   only `--part "할 일 <n>"` withdraws a waiting item.
   To replace a choice under `대신 정한 것`, put `I-<c>-<n> 대신 <replacement>` in a task.
   For a few Outline sentences, put one numbered task line (`- 1: …`) together
   with fenced `old` and `new` pairs under `tasks`; any other task needs its own story. Commit the story, run
   `outline_change show "$P" "$DECISION"`, show that whole output, and apply
   with `--digest` and the exact numbered approval via `--answer`. For a larger
   change record the reopening task `개요 다시 조정`; attach the slice plan or
   abandonment block only as specified in `SPEC.md` §4. Finish with `spec-git`
   step 2 and derive mode again.

   Ordinary decision JSON example:

   ```json
   {
     "title": "검색 결과는 최근 순으로 먼저 보여 준다",
     "status": "유효",
     "situation": "검색 결과 정렬 순서가 정해지지 않았다.",
     "words": ["최근 순으로 먼저 보여 주세요."],
     "decision": "검색 결과 기본 정렬을 최근 수정 시각 내림차순으로 둔다.",
     "features": [1]
   }
   ```

   Outline sentence change JSON example:

   ```json
   {
     "title": "개요에서 사용 주기를 일 단위로 고친다",
     "status": "반영-기다림",
     "situation": "승인된 개요의 사용 주기 문장을 하루 단위로 바로잡는다.",
     "words": ["하루에 한 번 쓰는 것으로 고쳐 주세요."],
     "tasks": "- 1: 개요 사용 주기 문장을 고친다\n```old\n사용자가 기능을 씁니다.\n```\n```new\n사용자가 기능을 하루에 한 번 씁니다.\n```"
   }
   ```
