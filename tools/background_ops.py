from tools.registry import register_tool
import asyncio
import uuid
import logging
from typing import Callable, Set
from tools.database_ops import (
    add_background_task,
    list_background_tasks as _db_list_background_tasks,
    update_background_task,
)

logger = logging.getLogger(__name__)

# Keep a reference to tasks to avoid garbage collection
_background_tasks: Set[asyncio.Task] = set()


@register_tool()
async def run_background_mission(
    user_id: int, objective: str, mission_coro: Callable
) -> str:
    """Spawn a long-running mission in the background and return a Task ID."""
    task_id = str(uuid.uuid4())[:8]  # Short unique ID

    # Record in DB as running
    add_background_task(task_id, user_id, objective)

    # Create the background worker
    async def worker():
        try:
            logger.info(f"Starting background mission {task_id}: {objective}")
            # The coro should be a function that takes task_id and returns a result string
            result = await mission_coro(task_id)
            update_background_task(task_id, "completed", result)
            logger.info(f"Background mission {task_id} completed.")
        except Exception as e:
            logger.error(f"Background mission {task_id} failed: {e}")
            update_background_task(task_id, "failed", str(e))

    # Fire and forget
    task = asyncio.create_task(worker())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)

    return f"Mission started in the background. Task ID: `{task_id}`. I will notify you when it's done."


@register_tool()
async def dispatch_parallel_agents(
    user_id: int,
    objectives: list[str],
    mission_coro: Callable,
    wait_for_completion: bool = False,
) -> str:
    """Spawn multiple tracked agents in parallel; optionally wait for completion."""
    if not objectives:
        return "No objectives provided."

    logger.info(f"Dispatching {len(objectives)} parallel agents for user {user_id}")

    task_specs: list[tuple[str, str, int]] = []
    for index, obj_val in enumerate(objectives, start=1):
        if isinstance(obj_val, dict):
            objective = obj_val.get("objective", str(obj_val))
        else:
            objective = str(obj_val)
            
        task_id = str(uuid.uuid4())[:8]
        labeled_objective = f"[parallel:{index}/{len(objectives)}] {objective}"
        add_background_task(task_id, user_id, labeled_objective)
        task_specs.append((task_id, objective, index))

    async def worker(task_id: str, objective: str, index: int):
        try:
            logger.info(
                "Starting parallel agent %s/%s (%s): %s",
                index,
                len(objectives),
                task_id,
                objective,
            )
            result = await mission_coro(objective, task_id)
            update_background_task(task_id, "completed", str(result))
            logger.info("Parallel agent %s completed (%s)", index, task_id)
            return (task_id, objective, result)
        except Exception as e:
            logger.error("Parallel agent %s failed (%s): %s", index, task_id, e)
            update_background_task(task_id, "failed", str(e))
            return (task_id, objective, e)

    workers = [worker(task_id, objective, index) for task_id, objective, index in task_specs]

    if wait_for_completion:
        results = await asyncio.gather(*workers, return_exceptions=False)
        output = [f"### Results for {len(objectives)} Parallel Agents:"]
        for i, (task_id, objective, result) in enumerate(results, start=1):
            if isinstance(result, Exception):
                res_str = f"Error: {str(result)}"
            else:
                res_str = str(result)
            output.append(f"\n#### Agent {i}: {objective}\nTask ID: `{task_id}`\n{res_str}")
        return "\n".join(output)

    for coro in workers:
        task = asyncio.create_task(coro)
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)

    lines = [
        f"Launched {len(task_specs)} parallel background agents.",
        "Track status with `list_background_tasks`.",
        "Task assignments:",
    ]
    for task_id, objective, index in task_specs:
        lines.append(f"{index}. `{task_id}` -> {objective}")
    return "\n".join(lines)


@register_tool()
def list_background_tasks(user_id: int = 1, limit: int = 10) -> str:
    """List recent background missions, parallel tasks, and durable OS jobs for the current user."""
    if not isinstance(limit, int) or limit < 1:
        return "Error: `limit` must be a positive integer."
    capped = min(limit, 100)
    rows = _db_list_background_tasks(user_id=user_id, limit=capped)
    from tools.database_ops import list_background_jobs

    jobs = {j["job_id"]: j for j in list_background_jobs(user_id=user_id, limit=capped)}
    if not rows and not jobs:
        return "No background tasks found."

    lines = [f"### Recent Background Tasks ({len(rows)} shown):"]
    seen_ids: set[str] = set()
    for task_id, objective, status, created_at in rows:
        seen_ids.add(task_id)
        if task_id in jobs:
            j = jobs[task_id]
            lines.append(
                f"- `{task_id}` [{j['status']}] ({created_at}): {objective} "
                f"— progress `{j['progress_pct']:.1f}%` ({j.get('progress_stage', '')})"
            )
        else:
            lines.append(f"- `{task_id}` [{status}] ({created_at}): {objective}")

    for jid, j in jobs.items():
        if jid not in seen_ids:
            lines.append(
                f"- `{jid}` [{j['status']}] ({j.get('created_at', '')}): [{j['kind']}] {j['name']} "
                f"— progress `{j['progress_pct']:.1f}%` ({j.get('progress_stage', '')})"
            )
    return "\n".join(lines)


async def cancel_all_background_tasks():
    """Cancel all pending background missions on system shutdown."""
    if not _background_tasks:
        return
    
    logger.info(f"Cancelling {len(_background_tasks)} background tasks...")
    for task in _background_tasks:
        task.cancel()
    
    # Wait for all tasks to acknowledge cancellation
    await asyncio.gather(*_background_tasks, return_exceptions=True)
    _background_tasks.clear()
    logger.info("All background tasks cancelled.")

