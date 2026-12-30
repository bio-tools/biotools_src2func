# Consolidate mapped bio.tools functions

Each function below represents one or more source modes. Group functions when a user would understand them as one capability and the operations can share a bio.tools function without suggesting misleading input or output relationships. Use the source-mode names, operation descriptions, and directional I/O to make that decision. Preserve independent workflows and distinctly scoped data products. Shared file formats or an EDAM operation alone provide weak grounds for grouping.

For example, consider grouping SAMtools alignment conversion, sorting, and editing as alignment-file manipulation. Related alignment statistics and coverage commands may form a separate function. Keep reference sequence indexing distinct from alignment-file handling.

Return JSON with a `groups` array. Each group contains `functions`, a list of two or more supplied function IDs, and a short `rationale`. Use each ID at most once. Omit functions that should stand alone. An empty array keeps the current grouping. The builder retains all selected terms, their original directions, data-to-format attachments, and claim provenance.
