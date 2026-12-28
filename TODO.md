# TODO

## Fix the optional sub-units of Mécatronique UE 3.6* in `table_chunks.py`

**Problem.** `PE_Mecatronique.pdf`, page 5: UE 3.6* holds 4 optional sub-units of 2 courses each. The footnote says
"choisir une unité optionnelle parmi les 4 présentées". The PDF table (pdfplumber rows):

| UE | Sub-unit (column 2) | Course |
|---|---|---|
| UE 3.6* | Systèmes de transmission | Transmission analogique de signal, Transmission numérique de signal |
| | Commandes évoluées | Commande robuste, Soft computing |
| | Systèmes industriels | Supervision des systèmes automatisés, Réseaux locaux industriels |
| | Electrotechnique avancée | Convertisseurs multi-niveaux, Machines spéciales |

`study_plan_chunks()` reads the UE name only on the row whose first cell starts with "UE", so the 8 course chunks
(ids 478 to 485) all say "UE 3.6* (Systèmes de transmission)". It is wrong for 6 of the 8 courses, in the RAG
answers and in the graph (where the UE name is left empty for now: `UNRELIABLE_UE_NAMES` in `kg/load_graph.py`).
The credits of these rows are in merged cells: most of them come out empty.

**Plan (separate commit).**
1. Before: `python evaluate.py --compare` and `python evaluate_answers.py --mode semantic`, keep the numbers.
2. In `study_plan_chunks()`: when the first cell is empty and the UE-name column is filled, update `ue_name`
   (keep the UE code). Look at the merged credit cells at the same time.
3. `python chunk_documents.py`, `python embed_chunks.py`. Check that the chunk count and ids stay the same
   (only the text of chunks 478 to 485 should change).
4. After: the same two evaluations; write the before/after in `results.md`.
5. Graph: decide whether the 4 sub-units become `Option` nodes (type "unite optionnelle"), then remove
   `("mecatronique", "UE 3.6*")` from `UNRELIABLE_UE_NAMES` and reload with `python -m kg.load_graph --reset`.
