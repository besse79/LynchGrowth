# Private research only

Run python3 -B -m research_v13 --html < panel.json > statement.html from the repository root.
Omit --html for the JSON trace. Check the exit code before reading the output.
The panel contract is illustrated by test_research_v13.py. Its artificial data is only for tests.
Use one frozen universe, research_only true, ordered sessions and timestamped evidence.
The account starts at 500 EUR. No ledger writes, certified performance or trading authorization.
The source digest identifies the input and does not authenticate the provider.
Category scoring uses lynch_strategy.rank_candidate. The threshold remains 70. Missing evidence on a holding interrupts the simulation.
