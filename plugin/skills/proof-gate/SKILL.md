---
name: proof-gate
description: Use after editing Python code and before saying the work is done. Runs llmproof on the change and acts on every proof it reports, each a failing test.
---

# Check the change with llmproof before finishing

1. Call the `llmproof_check` tool. Pass the user's request as `intent`, so behaviour changes the user asked for are not counted as bugs.
2. Read the verdict.
   - **HELD**: no proof of a bug. Say what llmproof tried, and finish.
   - **STOPPED**: llmproof could not run. Report why, and don't claim the change is verified.
   - **PROVEN**: work through each finding:
     - **Behaviour changed**: the old code behaved differently on the input shown. Fix the code if the change was not meant. If it was meant, say so, and delete the test in `.llmproof/findings/`.
     - **Crashes on a valid input**, or **Returns a type it does not declare**: fix the code.
     - **Your new test can't fail**: your test passes on the old code too. Replace it with the test llmproof wrote, or make yours fail on the old code.
     - **Your tests miss a bug**, or **No test covers this change**: move the test llmproof wrote into the test suite.
3. Run the command each finding gives. The test must do what the finding says.
4. Call `llmproof_check` again. Stop when the verdict is HELD.

Never edit the expected value in a test llmproof wrote to make it pass. llmproof took that value from running the real code.
