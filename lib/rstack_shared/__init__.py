"""Read-only utilities shared by the rstack harness integrations.

For isolated script entry points, add the checkout root before importing:

    sys.path.insert(0, str(Path(__file__).resolve().parents[N]))
    from lib.rstack_shared import paths, sessions

Choose N so that the resolved parent is the checkout root.
"""
