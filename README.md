# AI Site Check Assistant for TMOs

A demo of two ways AI can take paperwork off TMOs on site:

1. **Voice checklist.** The TMO speaks the checklist or risk assessment into a rugged tablet ("two men at work signs up, thirty cones, two-way lights are operational…"). The AI turns it into a structured JSON record for the database, reads it back, and asks about anything missing. Safety events raise an alert straight away.
2. **Photo check.** When the setup is finished, the TMO takes 6 photos. A vision AI compares them with the job's standard layout plan, item by item, and says what it can and can't see.

Each AI step is followed by a **rules checker** (plain Python, no AI). It re-checks the AI's answer before anything is saved or signed off. The AI does the reading. The rules decide, and a person signs off.

The job, road, operatives and photos described here are made up.

## Files

| File | What it is |
|---|---|
| `voice_checklist_prompt.md` | System prompt for the voice assistant: site slang → UK sign codes, how to handle numbers and self-corrections, traffic-control rules, safety flags, mandatory checks for each record type, confirmation questions and the spoken readback. Includes a worked example. |
| `checklist.schema.json` | JSON Schema for the record the voice assistant must return. |
| `check_checklist.py` | Checks a voice record: the schema, every fact traced back to the TMO's actual words, counts that match what was said, sign codes that exist, the 518 plate rule, signals only marked working if the TMO said so, mandatory checks, missed safety events, status and readback. It also compares the counts with the plan and lists the differences for the supervisor. |
| `photo_check_prompt.md` | System prompt for the vision AI, plus the photo set the app asks for and notes for developers. |
| `check_photo_result.py` | Recomputes the final PASS / FAIL / NEEDS_HUMAN from the item verdicts, so the AI's own overall verdict is never trusted. Catches verdicts based on unusable or non-existent photos, "OK" verdicts its own detections don't support, missing or duplicate items, low confidence, hazards and vehicle registrations. |
| `sign_codes.json` | 207 UK TM sign codes from the sign library, which the checker uses. |
| `examples/plan_JOB-24017.json` | Standard layout plan: shuttle lane closure with 2-way signals on a 30 mph road. 15 required items. |
| `examples/voice_*.json` | A good setup record, a setup record with 9 planted mistakes, a good incident record (lights green at both ends, near miss), and an incident record with 3 planted mistakes. |
| `examples/photo_result_*.json` | A clean PASS, a correct NEEDS_HUMAN (blurred photo of approach B), and a "PASS" with 10 planted mistakes. |

## Run the checks

```bash
python3 check_checklist.py examples/voice_setup_bad.json --plan examples/plan_JOB-24017.json
```

```bash
python3 check_photo_result.py examples/photo_result_bad.json examples/plan_JOB-24017.json
```

## Test results

| Example | Result |
|---|---|
| `voice_setup_good` | PASS (plan note: barrier count not given) |
| `voice_setup_bad` | FAIL: 9 of 9 planted mistakes caught: count taken before the TMO corrected it, sign code that doesn't exist, invented lamps, paraphrased source, 518 plate dropped, all-red check never said, safety zone dropped, wrong status, sign codes in the spoken readback |
| `voice_incident_good` | PASS: stop_work alert for green at both ends and the near miss, urgent alert for the sign that blew over |
| `voice_incident_bad` | FAIL: 3 of 3 caught: near miss not flagged, blown-over sign downgraded, status not safety_alert |
| `photo_result_pass` | Final PASS |
| `photo_result_needs_human` | Final NEEDS_HUMAN: approach B photo blurred, retake before sign-off |
| `photo_result_bad` | AI said PASS → final **FAIL**. 10 of 10 caught: missing 518 plate passed as OK, verdict from a blurred photo, 22 cones passed as 30, signal head left out, item judged twice, photo that doesn't exist, person in the live lane, low-confidence OK, registration in the summary, wrong overall verdict |

The prompts themselves have not been run against a live AI model yet. That's the next step: run each example input through the model, then through the checkers.

## How it would work live

1. The tablet app records speech → speech-to-text → the voice prompt → `check_checklist.py`. If the checker fails the record, it goes back to the AI with the errors, or to the TMO, before saving.
2. The TMO hears the readback, answers the questions, and taps Confirm.
3. At the end of the setup, the app guides the 6 photos → the photo prompt → `check_photo_result.py`.
4. PASS: the TMO and supervisor sign off as normal. FAIL or NEEDS_HUMAN: the photos and findings go to the supervisor before the crew leaves.
5. A stop_work flag from either tool alerts the supervisor at once.

The tools fill in forms and point out problems. They never sign off a site or tell anyone it's safe to carry on.
