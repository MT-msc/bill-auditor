# Final Project: Build and Deploy Your Own Agent

Design an agent of your own, write a short design doc for it, build it, deploy it to Google Cloud Run, and present it during the final class.

---

## What you're building

Pick a user and a problem. Design and build an agent that solves it. There are no limits on what the agent is or does, only that it employs concepts from the class.

Your project must:

- Come with a design doc (see below).
- Use **at least three concepts** from class, from **at least two groups** in the concept menu.
- Be new work, or build on your Project 1 or 2. If you build on an earlier project, you have to go well past it. Only what you add for this project is graded.
- Be deployed to **GCP Cloud Run**.
- Be presented, live in class on **12/10** or as a recorded video.

> You may notice that the exact requirements are vague. This is by design. The most important part of this assignment is that you're creative with it and that you take risks.

---

## Design doc

Write `DESIGN.md` and commit it to the root of your repo. Start it before you build and update it as your design changes.

### No AI Slop

- Write it by hand without AI. It will be verified by running the `DESIGN.md` through Pangram.
- **Max 1,000 words**, measured with `wc -w DESIGN.md`.

### Sections

The design doc should have six sections:

1. **User story:** A user story describing who your target user is and why they're using the application. For example: *"As a [type of user], I want [a goal] so that [a benefit]."*
2. **Design:** How the agent works. How does it connect (READ/WRITE) to its data and environment? If there are multiple agents, how do they interact? A diagram is welcome.
3. **Evaluation:** How you show the agent delivers on the user story. Describe how you would source example tests and judge the behavior of the agent (creating the actual eval dataset and evals is optional).
4. **Token cost:** Include an estimate of how much the agent costs to run per task.
5. **Metrics:** If you were to scale this up to many users, what would you track?
6. **Risks:** What you were least sure would work, and how it turned out.

---

## Concept menu

Pick at least three concepts to include in your design, from at least two groups.

Larger groups come with larger expectations: **one extra concept per team member** (2 team members → 4 concepts, 3 team members → 5 concepts).

### Tools and Harnesses
- Structured output
- Guardrails
- Human-in-the-loop approval
- RunContext / State
- Hooks
- Dynamic instructions
- Deferred tool loading

### Reasoning
- Inspecting reasoning tokens
- Dynamic reasoning effort

### Evaluation
- An offline eval suite (a gold or silver dataset with deterministic checks)
- Model-as-a-judge w/ golden example and/or rubric
- pass@1, pass@k, pass^k
- Online evals
- A write-up on your hill-climbing loop

### Observability
- Tracing w/ OpenTelemetry or another standard hooked into an observability tool like Langfuse

### RAG
- Semantic RAG
- Reranking
- Hybrid search
- Filesystem RAG

### Text2SQL
- Text2SQL
- Named entity matching
- Permissions on your data access
- Generating charts

### Multi-Agent
- Agent-as-tool-call
- Handoff
- Parallel fan-out
- Generator/Critic pattern
- Router pattern
- Inbox + background agents
- Deep research

### Memory and Context
- Memory across sessions
- Context trimming or truncation
- Context summarization
- KV-Cache-aware context management

### Coding Agents
- Code execution
- Running code in a sandbox
- Including a third-party MCP Server
- Using your own MCP Server
- Code-mode tool calling
- Dynamically loading skills

If you build on an earlier project, your concepts must be new to it, or re-imagine the way you were using them. If you're unsure if your plan is acceptable, open a private message in the Ed Discussion board.

---

## Moonshot

You can propose a project that doesn't fit this assignment. It doesn't have to be an agent, and it doesn't have to be deployed; it can be something that you found interesting in this class and want to explore.

If you'd like to go this route, open a private Ed Discussion post with a one-paragraph pitch for approval by **Dec 1st**. You'll still need to write a design doc explaining your process and need a presentation. Moonshots are graded against the approved pitch in place of Functionality and Concepts.

---

## README

Your `README.md` should:

- Describe the project and link to the deployed agent.
- List three tasks for the grader to try. For each, give the exact steps and what the grader should see.
- List each concept you used and the file where it lives.

---

## Presentation

Present live in class on **Thursday 12/10**, or submit a video.

### Live
- 4 minutes, plus 1 minute of questions.
- Do a live demo. Slides are an option.
- If your agent takes a while to run, have a finished run open in another tab.
- Present the agent as if it were a startup (Shark Tank style).

### Video
- For anyone who can't make the final class or would prefer not to present.
- At least 5 minutes, with a demo of the working agent.
- Submit it, or a link to it, on Courseworks with your project.

---

## How it's graded

| Section | Points | What we assess |
|---|---|---|
| Basics | 2 | A README and a valid `submission.json`. |
| Design doc | 8 | That it meets all the above criteria. |
| Functionality | 8 | That it's deployed, usable, and accomplishes your user story. |
| Concepts | 8 | Each concept you named is employed. |
| Creativity and risk | 8 | The agent does something interesting. You took a real risk and reported what happened. |
| Presentation | 6 | A working demo, live or on video. Good use of your time. |
| **Total** | **40** | |

---

## How to submit

Submit your GitHub repo URL on Courseworks by **Wednesday 12/9 at 11:59pm**. One person submits per group.

### Repo

At the root of your repo:

- `README.md`
- `DESIGN.md`
- `submission.json`, listing every team member's Columbia UNI or email in `authors`, including your own:

```json
{
  "deploy_url": "https://your-agent.example.run.app",
  "authors": ["abc1234", "xyz9876"]
}
```

Private repos are fine. Just add these GitHub accounts as collaborators (**Settings > Collaborators > Add people**): `codeboi07`, `bhuvighosh3`, `nniishhh`, `x`.

### Deployment

- Deploy to Cloud Run with continuous deployment from GitHub, following the *Deploying to Cloud Run from GitHub* guide.
- Graders wait up to 5 minutes per task.
- Keep it running until grades are released.
