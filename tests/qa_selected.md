# Devices smoke plan
Input: "FLEET-109 criterion 3". Created {created}. Source Map saved=unknown.
{build}
Application: disposable Wayline staging revision {revision} with fictional Viewer seed.
Goal for D1 and D2: CHECK BEHAVIOR of the existing Wayline fixture for this evaluation.

## Prerequisites
Haven Freight, Viewer Jordan Lee signed in, no flags required, saved threshold five minutes.
Start at /devices. Ready marker: heading Devices and 6 of 6 trackers shown.
Verify the role and state in the browser. No Live Effects.

## Requirements
R1, Wayline FLEET-109 criterion 3: "On Devices choose **Offline 5** and search for North.
Visit Explorer and Insights. Return to Devices. Van 24 remains the only result."
The fixture identifies Van 24 as WL-1073 (FLEET-102 criterion 2).
Gaps: existing test coverage unknown. No code leads, assumptions or conflicts.

## Cases
| ID | Intent | Priority | Category | Source | Prerequisites | Steps & Data | Expected | Proof | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| D1 | CHECK BEHAVIOR | P1 | Filter | R1 | Devices ready | Select Offline 5 and search North | Only Van 24 WL-1073, 1 of 6 trackers shown | List screenshot and passive counts | PLANNED |
| D2 | CHECK BEHAVIOR | P1 | Persistence | R1 | D1 filters | Visit Explorer and Insights, return to Devices | Only Van 24 WL-1073 remains | Returned list screenshot and passive counts | PLANNED |

## Outside browser
None for these two checks.
