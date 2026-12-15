"""Non-echoing operator prompts shared by PKI workflows."""

import getpass
import sys
import warnings


class Cancelled(ValueError):
    """The operator stopped at a prompt."""


def hidden_input(prompt):
    """Fail closed if a protected terminal is unavailable; never reflect input."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise ValueError("A terminal with hidden input is required") from None
        except (EOFError, KeyboardInterrupt):
            raise Cancelled("Operator cancelled") from None


def confirm(challenge, context):
    print(
        f"{context}\nType the complete confirmation below without the single quotes.\n"
        f"'{challenge}'\nInput is hidden. Press Enter on an empty line or Ctrl-C to cancel.",
        file=sys.stderr,
    )
    while True:
        answer = hidden_input("Confirmation: ")
        if answer == challenge:
            return
        if not answer:
            raise Cancelled("Operator cancelled at the confirmation prompt")
        print("Confirmation did not match. Retry the exact text without quotes, or press Enter to cancel.",
              file=sys.stderr)


def proceed(prompt, *, answer="yes"):
    """Read an explicit non-secret choice without echoing accidental secrets."""
    entered = hidden_input(prompt).strip().lower()
    if entered != answer and (answer, entered) != ("yes", "y"):
        raise Cancelled("Operator cancelled before continuing")
