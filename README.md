# TAPGuard Studio

This repository contains the implementation and examples that accompany our paper for the AAMAS 2027 Demonstration Track, *TAPGuard Studio: Interactive Analysis of Unsafe Schedules and Ordering Repairs in Multi-Agent Workflows*.

**Paper authors**

- **Agnieszka M. Zbrzezny** — Research and Academic Computer Network (NASK), Warsaw, Poland
- **Tomasz Krzywicki** — Gdańsk University of Technology, Department of Teleinformation Networks, Faculty of Electronics, Telecommunications and Informatics, Gdańsk, Poland

A workflow can pass every check when its actions run in the order written down. What happens when two agents run concurrently and one changes a value the other is about to use?

We built TAPGuard Studio to study this question on finite workflow models. You can compare the listed order with other orders allowed by the same prerequisites, replay a counterexample one action at a time, and check whether an extra prerequisite fixes the problem while still allowing every action to finish.

A recorded walkthrough of the Hermes tour is available at <https://youtu.be/HI6aeicxgGI>.

## Run locally

Install Python 3.12 with virtual environment support. From the repository root, run the launcher for your system.

**Linux**

```bash
bash run_linux.sh
```

**macOS**

```bash
bash START_TAPGUARD_MAC.command
```

The first run creates a virtual environment and installs the dependencies. Open <http://127.0.0.1:8501> in your browser. The analyses run locally and work offline after installation. Press Ctrl+C in the terminal to stop Studio.

## Start with the Guided Demo

**Hermes · shared approval route.** Two sessions share a route. The listed order passes, but another permitted order lets session A read the route written by B. Replay the four actions and inspect the last write before A's read. Then add one prerequisite and rerun the checker. Every maximal execution of the repaired model completes all four actions safely.

**E7b · scheduling, monitoring and guided repair.** An approval is valid for four time units. In one execution, five units pass before the commit. The guided search finds three prerequisites that restore safety and preserve completion. There is a cost: the critical path grows from five to nine model time units.

## Reproduce a result

Export the evidence ZIP at the end of a tour. In **Evidence checker**, open the ZIP and select **Reproduce analyses**. Studio reruns the recorded checks and reports whether the results agree. It compares the software environment separately.

To check the installation and run the test suite from the repository root:

```bash
TAPGuard_Demo/.venv-ui/bin/python TAPGuard_Demo/preflight.py --output preflight.json
TAPGuard_Demo/.venv-ui/bin/python -m unittest discover -s TAPGuard_Demo/tests
```
