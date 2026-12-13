# Research notes guiding Milestones 4-5

Short notes on the mechanisms we plan to borrow (2021-2026) and how each maps onto the layered OS. These are design
pointers, not claims of reproduced results.

| Mechanism | Idea | Use here |
|---|---|---|
| Transformer Circuits; Percepta-style disjoint residual slots | Features live in identifiable residual-stream directions and circuits. Writing to disjoint slots avoids interference. | Allocate reflex/memory layers in residual dims and neurons the Base ROM does not read, so overlays cannot perturb bit-exact kernel execution. |
| Arrow routing; LoRA-Flow | Choose or mix adapters per input (zero-shot routing from adapter singular vectors; dynamic per-token fusion gates). | Route `packs/*.tmk` and brains per intent instead of loading everything. |
| AlphaEdit | Project knowledge edits onto the null space of preserved knowledge, so old behaviour is unchanged. | Splice/edit acceptance: an edit must leave base probes (`post`, ramfs probe) exactly invariant. |
| WISE | Dual parametric memory: a side memory for edits plus a router that picks main or side memory. | `memory.tmk` as side memory with a gate, never edits to `base.tmk`. |
| Titans / MIRAS; Gated DeltaNet; Sparse Memory Finetuning | Test-time-updated neural memory (surprise-driven, gated delta rule), and updating only sparse, rarely used memory slots to limit forgetting. | Online learning in `memory.tmk`/`reflex.tmk` with sparse, gated writes and bounded interference. |
| CLS-ER; Sleep-time Compute; Doc-to-LoRA; Larimar | Complementary fast/slow learning systems, offline "sleep" consolidation, distilling documents into adapters, episodic memory with fast write and forget. | A consolidation job that moves stable episodic entries from fast memory into compact layers while idle. |
| SEAL; Absolute Zero; SkillWeaver; AlphaEvolve | Models that write their own fine-tuning data or edits, self-proposed tasks with verifiable rewards, skill/API synthesis from exploration, LLM-guided evolutionary code search with automatic evaluators. | M5 autonomous evolution: propose tools/edits, verify in-weights (`tc`/`tas` + `post`), keep lineage in `evo.tmk`, promote only verified winners. |

Common rule: every learned or evolved change is an overlay layer with a `base_abi_hash`. It passes the self-validation
gate and can be rolled back. The Base ROM stays immutable.
