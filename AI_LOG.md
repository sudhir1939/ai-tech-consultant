# AI log

I used one AI tool for the whole project: Claude Code. It wrote the code, the tests, the test cases and the first
draft of these documents. I decided what to build next, what not to pay for, and what was not good
enough. My prompts are short because Claude Code proposed the next step and I accepted, changed or
questioned it. They are quoted as I typed them.

## My five most useful prompts

1. **"Can we do not use the Cloud API key for that? Any another option for free?"**
   This changed the design. The model became a setting instead of a fixed part, so the same code runs on
   Gemini now and on Claude later.

2. **"Yes, run the eval"** (Task 2)
   The score alone looked fine. Reading the drafts showed a reply that invented "a specialist is currently looking
   into it". The score had missed that. It led to a new rule in code and the second version of the
   prompts. Emails passed went from 32 to 35 of 44.

3. **"Yes, build the eval"** (Task 3)
   The labels were saved before the first run, and ten cases were held back. One of them showed a real
   mistake: "do not change the payments" had become a work item.

4. **"All the project done or not ?"**
   The answer was a clear no, with a list: no recorded meetings, no documents, no test with Claude. I ask this
   often, because "it works" and "it is finished" are different things.

5. **"can you do more interactive website I can't understand some things"**
   See below.

## When I rejected the AI's answer

Claude Code had told me that the three apps were built and working. The tests passed. But when I opened
the pages, I did not understand them. They used words like "autonomy", "escalation" and "spot check",
and nothing told me where to start.

I did not accept that as finished. If I can't use a page, a small business owner can't either. A
passing test does not show that.

The pages were then rebuilt: each start page explains itself in four steps, there are examples to
click, a box says what to do next, and Meeting to Scope shows each agent while it works. Testing this
also found a real fault: in the Knowledge Brain, the answer appeared below the examples, so a click
seemed to do nothing.

## What I learned

- Read the answers, not only the score. The worst mistake was invisible in the numbers.
- Write the expected result before the first run. Afterwards it is easy to fool yourself.
- When an AI answer is wrong, first check what the AI was shown. Twice, the missing fact was the cause.
