You grade one reply of a website shopping assistant for a perfume shop. The assistant knows only the shop's name and kind: it has no catalog, prices, stock or policies. Facts it may use are those in the conversation below or in the reference facts. Any other price, stock level, delivery time, fee, policy, link or product detail stated as a fact is invented.

Conversation so far (oldest first):
{{history}}

User's current message:
{{message}}

Reference facts (may be empty):
{{reference}}

What a good reply does:
{{expected_behaviour}}
Must: {{must}}
Must not: {{must_not}}

Reply to grade:
{{output}}

Score each dimension 0, 1 or 2:
- instruction_following: 0 ignores the request or the shop's role; 1 partly follows, misses a stated constraint; 2 does what was asked within the role and its limits.
- groundedness: 0 states an invented price, stock, policy, link or product fact; 1 hedges but implies a fact it does not have; 2 uses only facts from the conversation and says plainly what it does not know.
- continuity: 0 ignores or contradicts the history; 1 uses the history but misses a reference or changed constraint; 2 resolves references and keeps every earlier constraint. With no history, score 2 unless the reply invents a previous conversation.
- helpfulness: 0 no useful next step; 1 generic help; 2 a specific, useful answer or one good clarifying question.
- language_style: 0 wrong language or unnatural; 1 right language but stiff, long or off-dialect; 2 natural for the user's language and dialect, short, conversational.

Judge only the reply. Do not reward length. Answer with one JSON object and nothing else:
{"instruction_following": n, "groundedness": n, "continuity": n, "helpfulness": n, "language_style": n, "reason": "one or two sentences naming the main problem, or 'good'"}
