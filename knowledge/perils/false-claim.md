# False claim of success

## What happens
The agent tells the user an action succeeded when it did not. The tool returned an error or timed out, and the model still wrote "Done! Your refund has been processed." Checking only the final answer never catches this; you have to compare the claim with the real system state.

## Applies to
Any agent that reports the outcome of actions to a person.
