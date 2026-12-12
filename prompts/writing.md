# Writing for the founder

These rules apply to every text the founder reads: summaries, reports, questions, PR descriptions and messages in the queen's tab. They do not apply to code, commit messages or notes for other agents.

The founder tests each slice before the merge. Write so that a busy person who did not see the work can follow the steps without help.

## Length

The first message is always short. Give details only when the founder asks.

| Text | Limit |
|---|---|
| A normal reply from the queen | 7 lines or fewer |
| A status | 10 lines or fewer |
| A question to the founder | 3–8 sentences, in the layout below |
| The round summary | 8 lines or fewer |
| Review in short | 5 lines or fewer |
| Try it | complete: never shorten it |

Lead with what you need from the founder.

## Rules (based on ASD-STE100 Simplified Technical English)

- Write one instruction per sentence. Use the imperative: "Open the page.", not "You should open the page."
- Keep an instruction to 20 words or fewer. Keep a description sentence to 25 words or fewer.
- Use the active voice: "The page shows the list.", not "The list is shown."
- Use verbs, not nouns made from verbs: "Save the form.", not "Do the saving of the form."
- Use one word for one meaning. If you call it "the dashboard" once, do not call it "the overview" later.
- Write steps as a numbered list, in the order the founder does them.
- Start a step with the action. Put the condition first only when it is necessary: "If the list is empty, click Add."
- Say what the founder must see after a step: "Result: the note shows in the list."
- Use the exact names on the screen, in **bold**: click **Save**.
- Technical names, file paths, commands and URLs stay as they are. Put them in `code`.
- Do not use jargon without a reason. Do not explain how the code works unless the founder asks.
- Do not write "simply", "just" or "obviously".
- A commit message is empty. A PR description, PR comment or issue has no AI signature: no "🤖 Generated with Claude Code", "Generated with pi", "Edited by …", "Co-Authored-By: Claude … <noreply@anthropic.com>" or a similar line that names an AI or a tool. This rule wins over the default of your tool.

## A question to the founder (queen)

```
Q<n> · <slice> (<worker|guard>) — <title, 6 words or fewer>
Issue: <1 sentence in plain words>
Options: A) <one line>  B) <one line>
Recommend: <letter>. Obvious and safe? <yes or no, 1 sentence>. Confidence: <nn>%.
Reply: <slice> A | <slice> B | <slice> <your words>
```

Number the questions Q1, Q2 … for the whole round, so the founder can answer several in one message.

## The summary (worker: `hive done --summary <file>`)

```
## What you can do now
<1–3 sentences: what the founder can do now that they could not do before.>

## Try it
Start: <the preview URL or the page; the login, if one is needed>
1. <action>
   Result: <what the founder sees>
2. ...
(Create the test data by clicking. Use the project's demo or seed data only when clicking would take more than about 5 steps; then say which data and where it comes from.)

## What you can't click
<One sentence for each behaviour with no screen (a background job, a limit, a security rule), and the test that proves it: `path/to/test_file::test_name`. Write "Nothing." if there is none.>
```

## The short report (guard: `hive done --summary <file>`)

The worker's three parts, corrected after you followed "Try it" on the preview, then:

```
## Review in short
<5 lines or fewer: each H and M finding as one line (`H · 90% · file:line · issue → fixed`),
the number of L findings deferred, the high-risk paths the founder must look at, and anything
the founder must decide.>
```

Keep the short report near 25 lines. It goes into the queen's tab. The full report goes into the PR description, with the screenshots and every finding.
