# Weekly engineering sync — 2026-12-19

Attendees: Maria (eng manager), Jonas, Aiko, Dev, Sam

**Sam:** Let me share my screen.
**Maria (eng manager):** I think we covered that last week.
**Dev:** Right.
**Aiko:** I think we covered that last week.
**Maria (eng manager):** Give me one second.
**Sam:** Sorry, I was on mute.
**Aiko:** I'll keep it short.
**Sam:** Let me share my screen.
**Maria (eng manager):** Agenda today: the 3.2 release, the flaky CI, the on-call rotation and the customer escalation from Northwind.
**Maria (eng manager):** Is that readable?
**Maria (eng manager):** Can everyone hear me?
**Aiko:** Okay, that's better.
**Jonas:** Release 3.2 is feature-complete. The only blocker is the migration script for the billing tables.
**Aiko:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the on-call page; nothing new there beyond what we said.
**Dev:** Can everyone hear me?
**Aiko:** Let me share my screen.
**Dev:** Coffee break after this item?
**Sam:** Is that readable?
**Maria (eng manager):** Makes sense.
**Aiko:** Right.
**Maria (eng manager):** Who owns the migration script?
**Aiko:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the CI page; nothing new there beyond what we said.
**Dev:** I think we covered that last week.
**Sam:** Good point.
**Maria (eng manager):** Good point.
**Maria (eng manager):** Sorry, I was on mute.
**Aiko:** Any objections?
**Aiko:** I'll take it. I can have the migration script reviewed and merged by Wednesday the 23rd.
**Dev:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the customers page; nothing new there beyond what we said.
**Dev:** Sorry, I was on mute.
**Sam:** Makes sense.
**Sam:** Coffee break after this item?
**Aiko:** Okay, that's better.
**Sam:** Let me share my screen.
**Maria (eng manager):** Great, Aiko owns the billing migration, due December 23.
**Dev:** Makes sense.
**Dev:** Could you zoom in a bit?
**Aiko:** No, sounds fine.
**Dev:** On CI: the integration suite fails about one run in six. It's the Kafka container starting slowly.
**Jonas:** Yes, loud and clear.
**Maria (eng manager):** Okay, that's better.
**Sam:** I'll keep it short.
**Aiko:** Makes sense.
**Maria (eng manager):** Give me one second.
**Sam:** Give me one second.
**Dev:** Okay, that's better.
**Sam:** We could just retry the whole job three times.
**Dev:** I think we covered that last week.
**Dev:** Let's move on.
**Sam:** Right.
**Jonas:** I think we covered that last week.
**Dev:** I'll keep it short.
**Sam:** Good point.
**Jonas:** I'd rather not hide flakiness with blanket retries.
**Sam:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the customers page; nothing new there beyond what we said.
**Dev:** Right.
**Aiko:** Yes, loud and clear.
**Sam:** Let me share my screen.
**Jonas:** Good point.
**Aiko:** Okay, that's better.
**Aiko:** Good point.
**Dev:** Could you zoom in a bit?
**Sam:** Can everyone hear me?
**Maria (eng manager):** Agreed, no blanket retries. Dev, can you add a proper readiness check for the Kafka container?
**Dev:** Could you zoom in a bit?
**Dev:** I think we covered that last week.
**Sam:** Could you zoom in a bit?
**Sam:** Coffee break after this item?
**Dev:** I think we covered that last week.
**Dev:** Yes, I'll add the readiness check by Tuesday the 29th.
**Maria (eng manager):** Just to add some context, this came up in the retro too, and the notes are in the wiki under the customers page; nothing new there beyond what we said.
**Sam:** Can everyone hear me?
**Sam:** No, sounds fine.
**Dev:** Okay, that's better.
**Jonas:** Right.
**Aiko:** Okay, that's better.
**Jonas:** Any objections?
**Maria (eng manager):** Can everyone hear me?
**Dev:** Can everyone hear me?
**Maria (eng manager):** On-call: Sam asked to swap the January 5 week.
**Aiko:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the customers page; nothing new there beyond what we said.
**Maria (eng manager):** Makes sense.
**Maria (eng manager):** Let me share my screen.
**Aiko:** Right.
**Sam:** Jonas agreed to take January 5 to 11, and I take his February 2 week.
**Aiko:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the CI page; nothing new there beyond what we said.
**Sam:** Good point.
**Dev:** Could you zoom in a bit?
**Maria (eng manager):** Any objections?
**Maria (eng manager):** Is that readable?
**Aiko:** Any objections?
**Maria (eng manager):** Is that readable?
**Sam:** Okay, that's better.
**Maria (eng manager):** Coffee break after this item?
**Maria (eng manager):** Sam, please update the PagerDuty schedule today so it's not forgotten.
**Jonas:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the CI page; nothing new there beyond what we said.
**Sam:** Let's move on.
**Jonas:** Coffee break after this item?
**Sam:** Coffee break after this item?
**Jonas:** Could you zoom in a bit?
**Jonas:** No, sounds fine.
**Maria (eng manager):** Coffee break after this item?
**Dev:** Okay, that's better.
**Jonas:** Could you zoom in a bit?
**Sam:** Will do today.
**Aiko:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the customers page; nothing new there beyond what we said.
**Aiko:** Yes, loud and clear.
**Jonas:** Right.
**Maria (eng manager):** Right.
**Jonas:** Let me share my screen.
**Jonas:** Makes sense.
**Dev:** Yes, loud and clear.
**Maria (eng manager):** Northwind escalation: their exports time out above 50,000 rows.
**Dev:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the CI page; nothing new there beyond what we said.
**Dev:** Let me share my screen.
**Dev:** Okay, that's better.
**Sam:** Can everyone hear me?
**Jonas:** Can everyone hear me?
**Maria (eng manager):** I think we covered that last week.
**Jonas:** Good point.
**Maria (eng manager):** Right.
**Sam:** No, sounds fine.
**Aiko:** We could stream the CSV instead of building it in memory.
**Aiko:** Can everyone hear me?
**Aiko:** Good point.
**Jonas:** Coffee break after this item?
**Jonas:** Yes, loud and clear.
**Maria (eng manager):** Is that readable?
**Jonas:** I can prototype streaming exports, but not before the release. Say January 9.
**Jonas:** Okay, that's better.
**Sam:** No, sounds fine.
**Sam:** Makes sense.
**Maria (eng manager):** Good point.
**Maria (eng manager):** Could you zoom in a bit?
**Maria (eng manager):** I'll keep it short.
**Aiko:** Is that readable?
**Maria (eng manager):** Fine. Jonas prototypes streaming exports by January 9. I'll send Northwind an update with that date by tomorrow.
**Sam:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the release page; nothing new there beyond what we said.
**Sam:** Any objections?
**Maria (eng manager):** Good point.
**Maria (eng manager):** I think we covered that last week.
**Jonas:** Is that readable?
**Dev:** Sorry, I was on mute.
**Aiko:** Is that readable?
**Dev:** Should we also give Northwind a temporary row limit bump?
**Aiko:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the CI page; nothing new there beyond what we said.
**Jonas:** No, sounds fine.
**Jonas:** Is that readable?
**Maria (eng manager):** Could you zoom in a bit?
**Maria (eng manager):** No, that would make the timeouts worse. Let's not do that.
**Dev:** Right.
**Sam:** Let me share my screen.
**Aiko:** Coffee break after this item?
**Aiko:** Give me one second.
**Jonas:** Last week we said Aiko would write the release blog post. Is that still on?
**Sam:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the release page; nothing new there beyond what we said.
**Jonas:** I think we covered that last week.
**Sam:** Is that readable?
**Aiko:** Give me one second.
**Sam:** Let's move on.
**Jonas:** Any objections?
**Aiko:** Give me one second.
**Jonas:** Sorry, I was on mute.
**Maria (eng manager):** Right.
**Maria (eng manager):** Marketing is writing it now, so drop that action item for Aiko.
**Dev:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the on-call page; nothing new there beyond what we said.
**Dev:** Sorry, I was on mute.
**Aiko:** Let's move on.
**Jonas:** Right.
**Jonas:** Right.
**Jonas:** Let me share my screen.
**Maria (eng manager):** Give me one second.
**Sam:** Let me share my screen.
**Maria (eng manager):** Next meeting is Monday the 28th. Thanks all.
**Jonas:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the release page; nothing new there beyond what we said.
