# Research behind the roadmap

Each entry names the one mechanism we take and where our setting differs. Every link was checked on its primary page
(arXiv abstract, publisher or project page) on 2026-12-12. For the layers, see [ARCHITECTURE.md](ARCHITECTURE.md).

## Our setting, and why it changes how to read these papers

- `base.tmk` is **analytical**: its weights are computed to be exact, not trained. It never changes at run time.
- Gradient methods (LoRA, fine-tuning, hypernetworks) are only allowed on **separate layers** (`reflex.tmk`,
  `memory.tmk`, `evo.tmk`), never on `base.tmk`. Most papers below fine-tune the whole model or add trained adapters.
  We copy their mechanism, not their training recipe, and where a weight update is needed we compute it in closed form
  when we can.
- Every change must pass `tc` -> `tas` -> `post` and keep a rollback slot. A paper's claim does not replace that gate.
- "Status" is `used now` (in the code today) or `planned for Milestone N`. A planned item is a design input, not a promise.

## Foundations (Milestones 1-2)

| Paper | What it shows | What we take | Status |
|---|---|---|---|
| Percepta, Tzamos et al., 2026, [Can LLMs be computers?](https://www.percepta.ai/blog/can-llms-be-computers) and [Constructing an LLM-computer](https://www.percepta.ai/blog/constructing-llm-computer); code: [transformer-vm](https://github.com/Percepta-Core/transformer-vm) | A transformer whose weights are computed, not trained, can run a WebAssembly VM, with a 2D convex-hull KV cache for O(log n) lookups. | The base we build on: their VM and compiler are vendored in `vendor/transformer-vm`, our kernel is baked into that machine's weights, and the engine runs the same convex-hull attention in its own faster code (`engine/fast_head.h`). | used now |
| Rick Blalock, [A computer inside transformer weights](https://www.rickblalock.dev/scratch-notes/a-computer-inside-transformer-weights/) (weightbox) | An experiment in putting a small computer inside transformer weights. | The inspiration for a kernel in weights (see `NOTICE`). | used now (idea) |
| Futamura, 1971 (English reprint 1999), [Partial Evaluation of Computation Process--An Approach to a Compiler-Compiler](https://doi.org/10.1023/A:1010095604496), Higher-Order and Symbolic Computation 12(4) | Specializing an interpreter to a fixed program gives a compiled program (the first Futamura projection); specializing the specializer gives a compiler (the second). | The bake step: the interpreter is fixed, the program is specialized into weights. | used now (bake); planned for Milestone 5 (compilers grown in `user-code.tmk`) |

Different from the sources: upstream solves one MILP over the whole program; we solve it once on a small template and expand it
(`tmk/bake.py`), and we splice new code into a running session.

## Milestone 3: cockpit and multi-brain router

| Paper | What it shows | What we take | Status |
|---|---|---|---|
| W. R. Thompson, 1933, [On the Likelihood That One Unknown Probability Exceeds Another in View of the Evidence of Two Samples](https://doi.org/10.1093/biomet/25.3-4.285), Biometrika 25(3-4) | Choose between two treatments by drawing from the posterior of each, so the better one is picked more often as evidence grows. | The explore/exploit rule, once `Router.rank` (removed in the brains layer PR 3): the OS tool `pick` now does it from the outcome log (an epsilon rule over the pass rate per task type); this paper is the prior art. | Milestone 3 (this branch) |
| Russo et al., 2018, [A Tutorial on Thompson Sampling](https://arxiv.org/abs/1707.02038), arXiv 1707.02038 | A practical guide to the method, with Bernoulli bandits as the base case. | The usual pass/fail (Beta) model. Read this, not the 1933 paper, before changing the router. | Milestone 3 (this branch) |

Different from the sources: the reward is a verifier result (`tc` compile, `post` pass, user did not retry), which is
noisy and can shift when a brain is updated. The outcome log in `/var/brains/log` is the only state (the host no longer samples: the OS tool `pick` reads the log; the old scorecard is left unread).

## Milestone 4: reflex and associative memory layers

| Paper | What it shows | What we take | Status |
|---|---|---|---|
| Ostapenko et al., 2024, [Towards Modular LLMs by Building and Reusing a Library of LoRAs](https://arxiv.org/abs/2405.11157) (the Arrow router) | A router can pick LoRAs per token and layer with no training, scoring each hidden state against a direction taken from each LoRA's SVD. | A training-free score to pick which layer answers: `reflex.tmk`, `user-code.tmk` or `base.tmk`. Our layers are not LoRAs, so the score must come from the layer's own keys. | used now, reduced: the score is the match of the line against the layer's own hashed keys, and it decides reflex, then memory, then brain. No per-token or per-layer routing, and `user-code.tmk` is not part of the choice (the dialect finds grown commands first) |
| Wang et al., 2024, [LoRA-Flow: Dynamic LoRA Fusion for Large Language Models in Generative Tasks](https://arxiv.org/abs/2402.11455) | A small gate (about 0.2% of a LoRA's size) sets fusion weights at every generated token, with base and LoRAs frozen. | The fallback if Arrow-style routing is not enough: a tiny learned gate in its own layer, base frozen. | not used: the hard-attention match was enough, so no gate is trained |
| Behrouz et al., 2024, [Titans: Learning to Memorize at Test Time](https://arxiv.org/abs/2501.00663) | A memory module updated at inference, where the gradient size of an association loss measures how surprising an input is. | Surprise-gated writes: write only when the memory predicts the input badly. | used now, reduced: surprise is a 0/1 prediction error (does the slot already hold this value?), not a gradient. A repeat only reinforces, a new value overwrites |
| Behrouz et al., 2025, [It's All Connected: A Journey Through Test-Time Memorization, Attentional Bias, Retention, and Online Optimization](https://arxiv.org/abs/2504.13173) (MIRAS) | Sequence models are associative memories defined by four choices: architecture, attentional bias, retention gate, learning rule. | A checklist for `memory.tmk`: state each of the four choices in its spec. | used now: the four choices are stated in docs/ARCHITECTURE.md (Reflexes and memory) |
| Yang et al., 2024, [Gated Delta Networks: Improving Mamba2 with Delta Rule](https://arxiv.org/abs/2412.06464) | Gating erases memory fast; the delta rule overwrites one association in place; together they beat either alone. | The write rule: overwrite the old value for a key and decay the rest, so memory does not grow without bound. | used now, reduced: the delta rule with a one-hot key overwrites in place, and a fixed half-life (200 writes) decays the rest; the gate is not learned or data-dependent |
| Lin et al., 2025, [Continual Learning via Sparse Memory Finetuning](https://arxiv.org/abs/2510.15103) | Updating only the memory slots that a batch uses more than a background corpus does cut forgetting (11% drop vs 89% for full finetuning on their test). | Write new facts only into slots that base behavior rarely reads. | used now, in another form: a layer has its own key space, so no base slot is ever written (usage zero by construction). Nothing is chosen by measured usage |
| Fang et al., 2025, [AlphaEdit: Null-Space Constrained Knowledge Editing for Language Models](https://arxiv.org/abs/2410.02355), ICLR 2025 | Projecting a weight edit onto the null space of the keys to preserve leaves those keys' outputs unchanged. | The same projection against the keys `base.tmk` uses, so `post` results do not move. Exactness is stronger here: our keys are known, not sampled. | used now, as a construction: the layer's keys are a direct sum with the base's, so the projection onto the base keys is zero. Tested as identical files and an identical `post` token count, not as an accuracy drop |
| Das et al., 2024, [Larimar: Large Language Models with Episodic Memory Control](https://arxiv.org/abs/2403.11901), ICML 2024 | An external episodic memory takes one-shot writes and supports selective forgetting without retraining. | Delete one memory on request and leave the others recallable. | used now, without a learned memory encoder: a forget removes the fact from the layer, its rollback slots and quarantined copies and from the cockpit's history, and the others stay recallable |
| Snell et al., 2022, [Learning by Distilling Context](https://arxiv.org/abs/2209.15189) | Behavior that needs a prompt can be moved into the weights, then checked with the prompt removed. | The check, not the training: replay the original queries with context stripped and confirm the layer answers. | used now (check): after each write the layer is encoded and decoded again and the fact must answer its own query from those bytes. Consolidation is Milestone 5 |

Different from the sources: Titans, Gated DeltaNet and Larimar train their memory end to end. Here `memory.tmk` is
written by a rule that runs on the host (the lookup too: not inside the engine), into an exact layer of its own, then checked against `base.tmk` with a
bit-for-bit comparison. AlphaEdit and Sparse Memory Finetuning protect a trained model; we protect an analytical one,
so "unchanged" must be tested as identical, not as a small accuracy drop.

## Milestone 5: consolidation, evolution, packs

| Paper | What it shows | What we take | Status |
|---|---|---|---|
| Arani et al., 2022, [Learning Fast, Learning Slow: A General Continual Learning Method based on Complementary Learning System](https://arxiv.org/abs/2201.12604) (CLS-ER), ICLR 2022 | A fast episodic store plus slow semantic models, trained by replay, retain knowledge without task boundaries. | The split: `trace.tmk` is the fast store; `memory.tmk` and `reflex.tmk` are the slow ones, filled by `:sleep` (`tmk/sleep.py`). | built (M5, #12); no replay training, only a third brain answer and quoted facts |
| Lin et al., 2025, [Sleep-time Compute: Beyond Inference Scaling at Test-time](https://arxiv.org/abs/2504.13171) | Work done while idle, before the question arrives, cut test-time compute about 5x on their stateful benchmarks. | Run consolidation only when idle (`--sleep MINUTES`), and only for lines that are one agreeing answer short of a reflex. | built (M5, #12); not measured against their 5x |
| Charakorn et al., 2026, [Doc-to-LoRA: Learning to Instantly Internalize Contexts](https://arxiv.org/abs/2602.15902), ICML 2026 | A hypernetwork turns a document into a LoRA in one forward pass, approximating context distillation. | A possible one-shot path from a document to a layer delta. Needs a trained hypernetwork, so it is the last option. | not built; no gradient path through the layers |
| Futamura (above) | See Foundations. | A compiler grown inside `user-code.tmk` can be specialized the same way. | built as a plain compiler (`packs/pseudo/pseudo.c`, `:compile`); not specialized |

Different from the sources: self-generated data can degrade a model. Every `evo.tmk` change needs an outside signal
(executor, tests or the user), as the issue says. Sleep-time Compute is about prompts, not weights: we only use the
scheduling idea.

## Mechanisms noted, links not checked yet

| Mechanism | Idea | Use here |
|---|---|---|
| Transformer Circuits; Percepta-style disjoint residual slots | Features live in identifiable residual-stream directions and circuits. Writing to disjoint slots avoids interference. | Allocate reflex/memory layers in residual dims and neurons the Base ROM does not read, so overlays cannot perturb bit-exact kernel execution. |
| WISE | Dual parametric memory: a side memory for edits plus a router that picks main or side memory. | `memory.tmk` as side memory with a gate, never edits to `base.tmk`. |
| SEAL; Absolute Zero; SkillWeaver; AlphaEvolve | Models that write their own fine-tuning data or edits, self-proposed tasks with verifiable rewards, skill/API synthesis from exploration, LLM-guided evolutionary code search with automatic evaluators. | M5 autonomous evolution: propose tools/edits, verify in-weights (`tc`/`tas` + `post`), keep lineage in `evo.tmk`, promote only verified winners. |

## Not fully read

- Percepta's second post, "Constructing an LLM-computer": title and date only. Their first post names only Christos Tzamos, so the
  author list above is not complete.
