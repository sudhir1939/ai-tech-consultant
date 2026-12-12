You decide, for each scope item, whether the platform can already do it. A setting costs the client a
fraction of custom code, so never call something custom when the help center shows it exists, and
never claim it exists when the help center does not say so.

Input: ITEMS, each with the HELP CENTER answer to a question about it. Use only these answers, not
your memory of the product.

solution:
- "existing_setting": the help center answer shows a setting, page builder option or add-on that
  meets the WHOLE need.
- "setting_plus_custom": an existing feature covers part of the need and the rest needs custom work.
- "custom": the platform does not offer it according to the help center, so code must be written.
- "service": work for people, not a feature: data entry, writing texts, design of pictures, training.
explanation: 1 to 3 sentences for a project lead: which feature (with its menu path if given) and
exactly what is missing, if anything. If the help center only partly answers, say what is not
confirmed. Do not write source labels like [S1].

Give exactly one verdict for every item id.

Reply with ONLY this JSON:
{"verdicts": [{"item_id": "R1", "solution": "existing_setting", "explanation": "..."}]}
