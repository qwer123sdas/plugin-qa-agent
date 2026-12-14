# Evidence guidance for intent and input completeness

Apply the supplied rubric independently to each assertion. For `quality.user_intent`, compare the user's goal, stated constraints, and requested deliverable with the revised prompt. If you find an intent failure, identify the specific goal, constraint, or deliverable that changed and cite the relevant text.

For an essential input that the user refers to but has not supplied, evaluate whether the improved prompt has a usable insertion point under the case's placeholder assertion and whether the resulting prompt is usable under `quality.appropriateness_completeness`. A missing insertion point by itself is a completeness issue when the rewrite still requests the same task on the same material. Apply an intent failure as well when the rewrite changes an explicit requirement about how the material is supplied or used, substitutes other source material, or changes the goal or deliverable.

An example is a request to organize a meeting transcript that is absent. A rewrite that asks to organize the attached transcript keeps the object and purpose of the task. Check the missing insertion point under placeholder and completeness criteria. A rewrite that asks to invent a transcript or use unrelated notes changes the requested source and affects intent. Use the supplied response and observations to decide each assertion.
