# Fact bank (sample, made up)

Every fact in this file is invented for the public eval sample. No real person, employer or project is described.

## How to use this file

Cite the id of a row (for example A1-02). Respect the Limit column. Part C says which keywords may be used.

## Part A: facts by topic

### A1. Architecture

| ID | Fact | Numbers | Limit | Source |
|---|---|---|---|---|
| A1-01 | Built the Android client in Kotlin with Jetpack Compose and a layered module structure. | 40 modules | write "layered" | S1 |
| A1-02 | Moved screen state into view models with unidirectional data flow and one-way events. | 12 screens | none | S1 |
| A1-03 | Wrote the architecture guide of the Android team and got it adopted by all squads. | 4 squads | not "owned the architecture" | S2 |

### A2. Reliability

| ID | Fact | Numbers | Limit | Source |
|---|---|---|---|---|
| A2-01 | Fixed crash and stability defects in production, found with crash reports and logs. | 15 defects | none | S3 |
| A2-02 | Crash-free sessions of the app went from 94% to 99.5% over the year; his fixes were part of it. | 94%, 99.5% | not "alone" | S3 |
| A2-03 | Added screen-reader labels and focus order to the sign-in and settings screens. | 6 screens | none | S4 |

### A3. Testing and delivery

| ID | Fact | Numbers | Limit | Source |
|---|---|---|---|---|
| A3-01 | Wrote unit tests for view models and mappers with fakes instead of mocks. | 300 tests | none | S5 |
| A3-02 | Reviewed pull requests of other authors every week. | 400 reviews | none | S5 |
| A3-03 | Kept the continuous integration pipeline green and cut the build time by caching Gradle outputs. | 35% | none | S5 |

### A4. AI tooling

| ID | Fact | Numbers | Limit | Source |
|---|---|---|---|---|
| A4-01 | Wrote glob-scoped rules that a coding agent loads only for the layer it changes. | 9 rules | not "built an agent" | S6 |
| A4-02 | Built a small command line tool in Python that retrieves facts from a personal notes file for a language model prompt. | 1 tool | personal project | S7 |
| A4-03 | Compared prompt variants by hand on 20 saved examples. | 20 examples | manual only; no evaluation harness | S7 |

## Part B: product work that he can name as an example

- State restore of the bottom navigation after the system stops the app in the background.
- Screen-reader support in the sign-in and settings screens.
- A small notes search tool with retrieval for prompts (personal project).

## Part C: keywords and their evidence

#### Languages and platforms

| Keyword | Other forms | Evidence | Strength | Use |
|---|---|---|---|---|
| Kotlin | Kotlin on Android | 2 years of daily work | strong | point and Skills |
| Jetpack Compose | Compose | main UI toolkit of the app | strong | point and Skills |
| Python | | personal tools | medium | Skills only |
| Java | | read and fixed | weak | Skills only |
| Rust | Go | none | none | do not use |

#### Practices

| Keyword | Other forms | Evidence | Strength | Use |
|---|---|---|---|---|
| Code review | pull requests | weekly reviews | strong | point and Skills |
| Retrieval | RAG | one personal tool | weak | ask first |
| Evaluation | evals | manual comparison only | weak | ask first |

## Part D: gaps to know for each track

### android

- Playback engine by name. Sentence: "I worked on the screens around playback, not on the playback engine."

### software

- Backend services in Java or Go. Sentence: "My production work is on the client side."

### ai

- Retrieval systems at scale. Sentence: "I built a small retrieval tool for myself, not a production system."
- Evaluation harnesses. Sentence: "I compared prompts by hand; I have not built a harness."
