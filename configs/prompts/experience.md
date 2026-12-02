# Experience update protocol

When this directive is active, the user has asked to learn, record, or update technical experiences. Call `learn_experience` successfully at least once before claiming that experiences were updated.

Use its exact arguments: `task` describes the work, `error` describes the observed failure or lesson context, and `resolution` describes the verified correction and reusable lesson. The runtime supplies `user_id`; do not pass it. For a lesson without a failure, state that no error occurred rather than inventing one. Do not record an unverified proposed fix as a successful resolution.

Use relevant conversation evidence, files, or `list_experiences` to avoid unsupported or duplicate entries. Exclude secrets and unnecessary personal data. If information needed for a truthful entry is missing, obtain it or report the limitation. A failed, denied, or unavailable memory call does not satisfy the request. Inspect the tool result before stating what was saved.

General facts belong in `memory_add`; reusable procedures may also belong in `develop_new_skill` or `optimize_skill`. Those calls do not replace the required `learn_experience` call for this request. Do not modify skills or identity without a relevant reason.
