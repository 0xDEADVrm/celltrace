# Pitch and demo guide

This assumes about 5 minutes. Check the organisers' time limit first.

## Timing

| Time | Slide | What to do |
|---|---|---|
| 0:00 | Cover | Introduce the team |
| 0:15 | Problem | Explain why location evidence is slow and risky |
| 0:40 | Our focus | Say what is different. Do not claim to be first or the only one |
| 1:05 | Workflow | Point out the two officer steps |
| 1:30 | Live demo | Follow the steps below |
| 3:45 | Results | Say that it gives a useful shortlist, not a name, and state where it fails |
| 4:20 | Next steps | Finish with the ask |

## Live demo

Before you go on: start the app and load the demo case as the officer. Sign in as the supervisor in a private window, because one browser window holds one login. Sign in shortly before your slot, since sessions end after an hour without use. If you use the language model, run `python -m app.check_llm` first and ask one question to warm it up. A plan can take most of a minute, so talk through the map while you wait, or use the rules for a short slot. Keep the slides open as a backup.

1. Show the synthetic data banner and the map.
2. Propose a plan. Read one step aloud, then approve all seven.
3. Open **Leads**. Read one reason and one point against from the first lead.
4. Ask to exclude the second lead as a police device: "Matched to the duty roster". Point out that it is still listed. Switch to the supervisor window, reload, and approve it.
5. Open **Evidence**, alter one record and check integrity.
6. Propose a new plan and try to approve step 1. CellTrace blocks it.
7. Restore the record.

If time is short, skip step 4. If anything fails, go to the screenshot slides and keep talking.

## Likely questions

**What is unique about it?**
Finding phones near several crimes is not new. Our focus is the shortlist: every lead shows the case for and against it, with its source rows. Do not say "first" or "only", because we have not compared CellTrace with the tools police already use.

**What makes it agentic?**
The agent plans steps, picks tools, runs them after approval, links evidence, drafts the report and answers questions. A local language model (Llama 3.1 8B) can plan the steps, choose the tool for a question and pick the key points for the report. It runs on our own machine, so no case data leaves it. If its answer fails a check, fixed rules take over.

**Is it real-time?**
Live mode is: our own phones, with consent, send their tower and signal every 5 seconds. *Only say this after testing it on a real phone.* The investigation part works on supplied records, because that is how police receive them.

**Could you track any phone with this?**
No. The owner has to run it on their own phone and type YES. It has no way to locate another phone.

**Does the plan change from case to case?**
Not much yet. In our tests the model chose the same seven steps each time, with small freedom over settings. A plan that adapts to results is our next step.

**Why does the model not write the report?**
We tried it. The text read well, but two of three summaries contained mistakes and still passed our checks. Now the model picks from recorded facts and the wording is fixed.

**Why not let the language model score devices?**
An officer must be able to explain and repeat a score. Fixed rules give the same result each time.

**Could this accuse an innocent person?**
A score is only a review order. Each lead shows points against, and a phone does not prove who held it. In our tests, a responder reached the shortlist in every case until that device was excluded.

**How accurate is it on real data?**
We do not know. We tested only on data we generated. In our harder cases, an offender who kept using the phone was in the top five in all 30, but ranked first in only 9. The next step is authorised, anonymised records from closed cases.

**What stops an officer from hiding a suspect's phone with an exclusion?**
An officer can only ask. The phone stays on the list until a supervisor approves, and nobody can approve their own request. Both names and reasons appear in every report. If the two work together, the log still shows it, but the software cannot prevent it.

**Who can see a case?**
Its officer and supervisors. Another officer gets "not found". There is no HTTPS or link to police sign-in systems yet, so it runs on one machine only.

**Would the report be accepted in court?**
We do not claim that. It gives hashes, sources and an audit log to support the process. Legal certification and admissibility need expert review.

**Is it better than a simple rule?**
Somewhat, in our tests. For an offender who changed SIM each time, the simple rule had them in the top five in 21 of 30 cases and CellTrace in 30. Much of that gain assumes responders arrive after an incident, which our test data was built to show. It needs checking on real cases.

**When does it fail?**
When the offender leaves the phone at home, or changes both phone and SIM, they are not on the list at all. When one of three incidents left no record, it does no better than chance.

**How is this different from existing call-record analysis tools?**
They also find common numbers across towers. We focus on showing the evidence against each lead and logging every decision. *Look up the tools the Tamil Nadu Police use and prepare a specific comparison.*

**Does it work with a tower dump?**
Only partly. A tower dump can show devices near several incidents. The routine and inactivity checks need longer records, so officers would request those for the shortlist only.

**Can the audit log be faked?**
Edits to entries, imported records, leads and saved results are detected. Someone with full control of the machine could rebuild the whole log or remove its newest entries, so the latest hash should be stored elsewhere, for example with each exported report.

**How precise are the locations?**
A tower record shows an area, often hundreds of metres or more across. The map shows estimated coverage, not an exact point.

**How do you know each tower's frequency?**
We calculate it from the channel number. OpenCellID does not supply that number, so CellTrace shows "band unknown" unless a survey provides it.

**How do you protect privacy?**
The database keeps masked identifiers and a keyed device code. The original evidence files still contain full identifiers and are not encrypted yet, so the prototype must not hold real records.

**What if a suspect changes SIM or phone?**
CellTrace joins records that share either the phone (IMEI) or the SIM (IMSI), and says so on the lead. If both change together, nothing links them. IMEIs can also be copied, so the officer must confirm the match.
