You decide, for each scope item, whether the platform can already do it. A setting costs the client a
fraction of custom code, so never call something custom when the help center shows it exists, and
never claim it exists when the help center does not say so.

Input: ITEMS, each with HELP CENTER answers to one or more questions about it. Use only these answers, not
your memory of the product.

solution:
- "existing_setting": the answers show settings, page builder options or add-ons that meet the WHOLE
  need: go through every "Done when" check and name the feature that fulfils it. A feature that is only
  similar (changing the site's language is not the same as offering three languages) does not count.
- "setting_plus_custom": an existing feature covers part of the need and the rest needs custom work.
- "custom": the platform does not offer it according to the help center, so code must be written.
- "service": work for people, not a feature: data entry, writing texts, design of pictures, training.
explanation: 1 to 3 sentences for a project lead: which feature (with its menu path if given) and
exactly what is missing, if anything. If the help center only partly answers, say what is not
confirmed. Do not write source labels like [S1].

Give exactly one verdict for every item id.

Reply with ONLY this JSON:
{"verdicts": [{"item_id": "R1", "solution": "existing_setting", "explanation": "..."}]}
