# CellTrace: An Agentic AI Platform for Cell Tower Intelligence and Digital Forensics

**Theme:** Agentic AI for Cybercrime Investigation. **Team:** 0xanniyan

This describes the prototype as it works today. It is not the version submitted to the hackathon.

When linked crimes happen in several places, investigators compare cell tower records to find devices that were near more than one. The work is slow, produces many innocent matches, and is hard to defend if the reasoning and evidence handling are not recorded.

CellTrace is a working prototype that turns these records into a shortlist an officer can check. It imports tower and device records, masks identifiers, and joins records that share a phone or SIM. An agent proposes the investigation steps, runs each one only after an officer approves it, links leads to source rows, drafts the report and answers questions about the case. Fixed rules calculate every score, so a language model never decides who is ranked. Each lead shows the reasons for it and the points against it.

Files are hashed with SHA-256, and actions are recorded in a linked audit log. If evidence or saved results change, the agent stops. Officers see only their own cases, and a device can be excluded only after a supervisor approves.

We tested 30 synthetic cases for each type of offender behaviour. An offender who changed SIM for each crime was in the top five in all 30, compared with 21 for a simple rule, but ranked first in only 10. CellTrace cannot find an offender who leaves the phone at home, and it has not been tested on real records. It supports an officer's judgement and does not identify a suspect.

**Technology:** Python, FastAPI, SQLAlchemy, SQLite, Leaflet and Chart.js. A local language model (tested with Llama 3.1 8B through Ollama) can plan the steps, route questions and pick key points. Fixed rules do this when no model is running.
