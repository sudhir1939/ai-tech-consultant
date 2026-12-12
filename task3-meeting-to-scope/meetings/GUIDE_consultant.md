# Role-play guide: your sheet (you are the consultant)

You record three client meetings. Your friend plays the client and has a secret sheet
(`GUIDE_client_SECRET.md`). **Do not open that sheet before all three meetings are recorded.**
Your surprise must be real.

| Meeting | Client | Length | File name |
|---|---|---|---|
| 1. First meeting | Home cooks website | 10 to 15 min | `01_home_cooks_first.txt` |
| 2. Follow-up | Same client, a week later | 5 to 10 min | `02_home_cooks_followup.txt` |
| 3. First meeting | Sports grounds website | 10 to 15 min | `03_sports_grounds_first.txt` |

## Before you start

1. Send your friend the secret sheet. They need 10 minutes to read it.
2. Ask: "Is it okay if I record this, and put the transcript in my assignment?" Go on only if they say yes.
3. Use made-up names, and no real phone numbers, emails or addresses.
4. Speak English.
5. **Record a one-minute test first** and check that you can get text out of it.

## How to record

Use any recorder or call app that gives you a **text transcript**. Many phones have this in their
voice recorder. In call apps it is often missing from the free plan, so test it.

- Accepted files: `.txt`, `.vtt`, `.srt`. If you can only copy the text, paste it into Notepad and save it.
- Best is a name before each line, like `Asha: We need...`. If there are no names, that is fine too.
- Keep the audio file as well. It proves that the meeting was real. Do not put it in the project folder.
- Only audio, no text? Keep it and tell me. We can look for a way to turn it into text on your computer.

## Your role

You are a consultant at a company that builds directory websites. A directory website is a list of
businesses that visitors can search. The client already has a simple one on your platform.

You do not need technical knowledge. Your job is to listen and ask.

**Meetings 1 and 3**

1. "Tell me about your business."
2. "What should the website do that it does not do today?"
3. "What else?" Ask this until they say "that is all".
4. When something is vague: "What do you mean by that? Can you give me an example?"
5. "What is most important, and what can wait?"
6. "Is there a date or a budget we should know?"
7. At the end, repeat what you heard in your own words.

**Meeting 2**

1. "You have seen our plan. What do you want to change?"
2. Repeat each change: "So you want... instead of...?"
3. "Is everything else still right?"

**Three rules**

- Never promise a price, hours or a date. Say: "I will check and send you a proposal."
- Do not say "that is easy" or "that is a setting". The app must find that out.
- Be normal. Small talk, "um", mistakes and interruptions are good. Real meetings are messy.

## After each meeting

1. Save the transcript in this folder: `task3-meeting-to-scope\meetings`.
2. **Do not correct the text**, not even wrong words. Only remove private information.
3. **Before the app sees it**, write down in `<file name>_answers.txt`:
   - each thing the client asked for
   - each thing they mentioned but do not want
   - for meeting 2: what is new, changed, removed, and just confirmed

   Your friend ticks what they really said on their sheet. Compare the two lists only after meeting 3.
   These lists are the correct answers we test the app against.

## Then use the app

The app needs free Gemini requests, so check that the daily limit has reset. The order matters:

1. Start Task 1 and Task 3, then open http://localhost:8003.
2. **New project:** add meeting 1 and click **Write the scope**.
3. Check the result, correct wrong hours, and **approve it**.
4. Open the same project and add meeting 2 under **Meetings**. Without the approval in step 3, the app
   has no agreed scope to compare with.
5. Make a second new project for meeting 3.

You can record meeting 2 right after meeting 1. It is more real if your friend sees the approved
proposal first.
