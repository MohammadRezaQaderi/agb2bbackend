# Proposal: telling the counselor about a worrying note

**Status: postponed, a separate follow-up. No alert exists today.** The responsible person, backup, response time, text for students and SMS will be decided with a psychologist and the organization. Nothing in this file is implemented, and no staff member should be told to expect an alert.

## Today

When a note matches the self-harm wording list (`games/safety.py`), the student sees a help card. The note is not stored or logged, and nobody is told. No help number is shown until the owner sets verified numbers.

## Proposed flow

1. The student submits the note and sees the help card at once. The alert must never delay or replace the card.
2. The server stores one alert record: student, counselor, time, and later "seen" and "followed up" with their times. **It does not store the note, the matching words or the game.**
3. The student's assigned counselor sees a banner in the panel: "this student may need to be contacted today", with the student's name and a "followed up" button.
4. Several notes within 24 hours update the same open alert, so the counselor is not flooded.

| Question | Answer |
|---|---|
| Who receives it? | Only the assigned `con` or `ocon`, checked with the same rule as the student page (`games/access.py`) every time it is opened. After a change of counselor the new one sees an open alert; the old one no longer does. |
| Who does not? | Schools, institutes, other counselors, other students, and the group report. |
| How is it delivered? | In the panel first. SMS is an optional second step. |
| What does the SMS say? | Only "open your panel, a student needs follow-up". No name, no reason. |
| What if no counselor is assigned? | The record is kept as "without counselor". The school or institute sees only a neutral request to assign a counselor to that student, without a reason. The counselor sees the alert once assigned. See decision 2. |
| What if nobody opens it? | After an agreed time it goes to a named backup person. See decision 3. |
| Is the note stored? | No. |
| How long is the alert kept? | Suggested: 12 months after follow-up, then deleted. |

## Why not the existing channels

- **`notifications` table:** it can address one user, but it keeps showing the message to the old counselor after a reassignment, and records only "read", not "followed up".
- **SMS:** the project can send only the sign-in code template. A new template must be approved by the SMS provider.

## Limits

- The wording list misses some worrying notes and will sometimes match a harmless one. "No alert" never means "no risk".
- A panel banner is seen only when the counselor signs in. It is not an emergency service.

## Decisions needed before building it

1. **What the student is told.** The games now say that a note is private unless shared. With alerts that is no longer the whole truth, so the student must be told beforehand. A psychologist should approve that text, the help card and the wording list. The help card ends with «شنیده می‌شوی» ("you will be heard"), which could suggest that somebody was told; today nobody is.
2. **No counselor:** is the neutral request to the school enough, or should one named person at the school receive the alert?
3. **Backup person and time limit**, including nights and holidays.
4. **SMS:** yes or no.

## Work if approved

One new table `game_help_alert` in the games installer (no existing table changes), two staff actions, a banner in the management panel, and tests for the role rules, reassignment, the missing counselor, repeated notes and a failing alert that must still show the help card.
