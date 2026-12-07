# Labelling guide

This guide defines the answers the system is measured against (the gold set). It was written before any label was given and is not changed afterwards without a note at the bottom of this file.

Every question is answered **yes** or **no**. There is no "maybe": when you cannot decide, follow the tie-break rule of that task and write a note.

## Who labels

Each item gets two independent labels:

- `human`: a person who reads the item and follows this guide.
- `model`: Claude Sonnet, given this guide and the same item. The pipeline itself runs on Claude Haiku, so the second labeller is not the system under test.

Neither labeller sees the other's answer or the pipeline's answer. Agreement between the two is reported as Cohen's kappa. Where they differ, the person reads the item again and sets `final`; where they agree, `final` is that answer.

## Known weaknesses, stated up front

- The person who labels also built the system. The second labeller and the written rules reduce that bias; they do not remove it.
- The prompts were written before the gold set. No prompt may be tuned on gold items; any tuning uses a separate development sample, and the gold files are locked by hash once complete.
- The sets are small. The results show where the system is weak; they are not statistical proof.

---

## Task 1: is this article relevant?

**You see:** the headline, the URL and the publication date. Open the article if the headline is not enough.

**Yes** if the article is mainly about Russia's war on Ukraine or a direct consequence of it:

- fighting, strikes, casualties, occupied territory;
- negotiations, ceasefire or peace proposals;
- sanctions on Russia, frozen assets, the "shadow fleet";
- military or financial support for Ukraine;
- the war economy and energy as affected by the war;
- sabotage, cyber attacks or drone incursions attributed to the war;
- positions of governments and leaders on any of the above.

**No** if:

- the war is only mentioned in passing (a business story with one sentence on "the war in Ukraine");
- the article is about Russia or Ukraine but not about the war (sport, culture, an unrelated court case);
- it is a live page, a video or audio item with no article text, or a quiz or newsletter.

**Tie-break:** would an analyst who follows where the war is heading lose something by not reading it? If yes, answer yes.

| Headline | Answer | Why |
|---|---|---|
| Ukraine says Starlink still restricted after Trump says limits lifted | yes | Military capability in the war |
| EU agrees new package of sanctions on Russian oil | yes | Sanctions |
| Russian skater returns to competition after doping ban | no | Russia, not the war |
| Wheat prices fall as global harvest beats forecasts | no | The war is at most a passing mention |
| Ukraine war: live updates | no | Live page, no stable text |

---

## Task 2: is this quote material?

**You see:** the article, and one passage in it: either words inside quotation marks, or a sentence in which the journalist reports what someone said.

Answer **yes** only if all three hold:

1. **On topic.** It is about the war or a direct consequence of it (the list in Task 1).
2. **Substantial.** It states a fact, a figure, a position, an intention, an assessment or an expectation that helps a reader understand where the war is heading.
3. **Self-explanatory.** A reader who sees only the passage, the speaker and the headline understands what it is about.

Answer **no** for:

- emotion or colour without content ("It was terrifying", "We are heartbroken");
- procedure and pleasantries ("We had a good meeting", "I will make a statement later");
- fragments ("very difficult", "a red line");
- a passage that depends on an unexplained "this", "it" or "they";
- a reported sentence that only repeats a direct quote by the same speaker in the same article.

It does not matter whether you believe the speaker. A false claim by a government is still material: it is that government's position.

**Tie-break:** would a policy analyst copy this passage into a briefing? If you hesitate, answer no.

| Passage | Answer | Why |
|---|---|---|
| "We will not recognise any occupied territory as Russian, now or ever" | yes | A position |
| "At least 600,000 people are without electricity after the strikes" | yes | A figure |
| The Kremlin spokesman said Moscow was ready for talks without preconditions. | yes | A reported position |
| "It was the worst night of my life" | no | Emotion without content |
| "This cannot continue" | no | Unexplained "this" |
| "very constructive" | no | Fragment |

**Passages the system did not find.** After judging the listed passages, read the article once more. If a passage that meets all three conditions is not in the list, add it as a missed passage. This is the only way to measure what the code never offered to the model.

---

## Task 3: does the newer quote make the older one obsolete?

**You see:** two quotes with their speakers and publication dates. The newer one was published on a later day.

**Yes** only if the newer quote shows that what the older quote says is no longer the current state **of the same thing**:

- a newer figure for the same count (the toll of the same attack, the number still without power after the same strikes);
- a forecast or plan that has since happened, been cancelled or been overtaken;
- a status that has changed (a ceasefire that held, then collapsed);
- a position the same party has since reversed.

**No** in every other case, in particular:

- two different events, places or periods, even of the same kind;
- the newer quote repeats, supports or adds to the older one;
- the older quote is an opinion, a principle or a demand that still stands;
- the newer quote is a rival's contradiction: disagreement is not an update;
- the newer quote describes an earlier state than the older one does.

**Tie-break:** answer no. Hiding a quote that is still current is worse than showing an old one.

| Older | Newer | Answer | Why |
|---|---|---|---|
| "600,000 are without power" | "Tens of thousands are still without power" | yes | Same count, newer figure |
| "Talks will begin in Geneva next week" | "The Geneva talks ended without agreement" | yes | The plan has been overtaken |
| "25 were killed in Kharkiv" | "12 were killed in Odesa" | no | Different attacks |
| "Russia must pay for the damage" | "Reparations are unrealistic", said by another party | no | A rival's view |
| "We will never give up Donbas" | "Our position on Donbas is unchanged" | no | The newer one confirms the older |

---

## Task 4: do the two quotes report the same remark?

**You see:** two quotes attributed to the same speaker, from two different articles.

**Yes** if both report the same remark made on the same occasion. One may be shorter, worded slightly differently by another outlet, or a journalist's paraphrase of the other.

**No** if:

- they are two different remarks, even on the same subject or in the same speech;
- the later one carries newer facts or figures;
- one of them makes a substantial claim that the other does not contain.

**Tie-break:** answer no. Hiding a distinct quote is worse than showing a near-repeat.

| A | B | Answer | Why |
|---|---|---|---|
| "Peace will come when Putin is convinced there is a stalemate" | "Peace will be achieved when Putin will be convinced that there is a stalemate" | yes | Two transcriptions of one remark |
| "The only thing worse than this war is a war that spreads" | The secretary said a wider war would be worse than the present one. | yes | A paraphrase of the same remark |
| "Zelensky doesn't know what he's talking about" | "It is time for Ukraine to get a new president" | no | Two different remarks |
| "We have delivered 40 systems" | "We have now delivered 55 systems" | no | A newer figure |

---

## Notes

Write a note whenever you used a tie-break rule or found the guide unclear. Notes are kept with the gold set and are the input for improving this guide in a later version.

## Changes to this guide

None.
