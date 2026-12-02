from tools.artifact_ops import (
    create_artifact,
    get_latest_artifact,
    list_artifacts,
    validate_artifact,
)
from tools.background_ops import (
    dispatch_parallel_agents,
    list_background_tasks,
    run_background_mission,
)
try:
    from tools.browser_ops import (
        browser_batch,
        browser_click,
        browser_click_at,
        browser_close,
        browser_crawl_step,
        browser_click_next,
        browser_extract_text,
        browser_navigate,
        browser_extract_links,
        browser_press_key,
        browser_screenshot,
        browser_scroll,
        browser_scroll_until_end,
        browser_type,
        browser_wait,
    )
    _BROWSER_AVAILABLE = True
except ImportError:
    _BROWSER_AVAILABLE = False
    browser_batch = browser_click = browser_click_at = browser_close = None
    browser_crawl_step = browser_click_next = browser_extract_text = None
    browser_navigate = browser_extract_links = browser_press_key = None
    browser_screenshot = browser_scroll = browser_scroll_until_end = None
    browser_type = browser_wait = None
from tools.cron_ops import (
    cancel_scheduled_task,
    get_scheduled_tasks,
    schedule_daily_task,
    schedule_task,
)
from tools.evolution_ops import (
    archive_proactive_memory,
    optimize_skill,
    self_upgrade_summary,
)
from tools.experience_ops import learn_experience, list_experiences
from tools.file_ops import (
    copy_file,
    delete_file,
    edit_file,
    file_info,
    list_dir,
    make_dir,
    move_file,
    read_file,
    search_in_file,
    send_to_telegram,
    write_file,
)
from tools.identity_ops import read_user_identity, update_user_identity
from tools.mcp_manager import list_mcp_servers, refresh_mcp_tools, wait_for_mcp_servers
from tools.mcp_ops import mcp_list_tools, mcp_run_tool
from tools.worktree_ops import enter_worktree, exit_worktree, list_worktrees
from tools.todo_ops import todo_write, todo_read
from tools.interaction_ops import ask_user_question
from tools.plan_ops import enter_plan_mode, exit_plan_mode
from tools.memory_ops import memory_add, memory_delete, memory_list, memory_wipe, memory_search
from tools.media_ops import transcribe_audio
from tools.mission_ops import create_mission, read_mission, update_mission
from tools.research_ops import (
    research_citations,
    research_clear,
    research_get_all_summaries,
    research_enqueue_from_crawl_step,
    research_get_next,
    research_queue_urls,
    research_store_summary,
)
from tools.long_running_ops import long_running_job
from tools.skill_ops import develop_new_skill, list_skills, read_skill
from tools.system_ops import (
    adjust_rate_limiting,
    powershell,
    run_bash,
    terminal_interactive_run,
    terminal_list,
    terminal_read,
    terminal_send,
    terminal_start,
    terminal_stop,
)
from tools.notebook_ops import edit_file_notebook
from tools.lsp_ops import lsp
from tools.terminal_control import (
    process_manage,
    terminal_env,
    terminal_history,
)
from tools.code_intel import (
    analyze_call_graph,
    dependency_graph,
    detect_affected_tests,
    refactor_code,
    trace_execution,
)
from tools.repl_ops import repl
from tools.tool_search_ops import tool_search
from tools.notification_ops import push_notification
from tools.snooze_ops import snooze
from tools.trigger_ops import remote_trigger
from tools.teach_ops import request_teach_access, teach_step
from tools.web_ops import browse_url, web_search
from tools.git_ops import (
    git_status,
    git_diff,
    git_log,
    git_commit,
    git_branch,
    git_stash,
)
try:
    from tools.gui_ops import (
        gui_mouse_move,
        gui_mouse_click,
        gui_type_text,
        gui_press_key,
        gui_screenshot,
        gui_send_screenshot,
        gui_get_screen_size,
        gui_analyze_screen,
        gui_find_element,
        gui_click_element,
        gui_observe_transition,
        gui_scroll_screen,
        gui_read_text_at,
    )
    from tools.gui.actions import gui_observe, gui_find, gui_action, gui_focus_window
    _GUI_AVAILABLE = True
except Exception:
    _GUI_AVAILABLE = False
    gui_mouse_move = gui_mouse_click = gui_type_text = gui_press_key = None
    gui_screenshot = gui_send_screenshot = gui_get_screen_size = None
    gui_analyze_screen = gui_find_element = gui_click_element = None
    gui_observe_transition = gui_scroll_screen = gui_read_text_at = None
    gui_observe = gui_find = gui_action = gui_focus_window = None
codebase_index = codebase_search = None
from tools.team_ops import (
    report_completion,
    request_help,
    spawn_worker,
    check_workers,
    spawn_team_discussion,
    cancel_all_workers,
    spawn_swarm,
    broadcast_swarm_message,
    read_swarm_messages,
    wait_for_swarm_message,
)
from tools.media_ops import generate_image
from tools.plugin_manager import PLUGIN_HANDLERS, PLUGIN_SCHEMAS

__all__ = [
    "TOOLS_SCHEMAS",
    "report_completion",
    "request_help",
    "spawn_worker",
    "check_workers",
    "spawn_team_discussion",
    "cancel_all_workers",
    "spawn_swarm",
    "broadcast_swarm_message",
    "read_swarm_messages",
    "wait_for_swarm_message",
    "copy_file",
    "delete_file",
    "edit_file",
    "file_info",
    "list_dir",
    "make_dir",
    "move_file",
    "read_file",
    "search_in_file",
    "write_file",
    "send_to_telegram",
    "list_skills",
    "read_skill",
    "develop_new_skill",
    "adjust_rate_limiting",
    "run_bash",
    "terminal_interactive_run",
    "terminal_list",
    "terminal_start",
    "terminal_send",
    "terminal_read",
    "terminal_stop",
    "create_mission",
    "read_mission",
    "update_mission",
    "create_artifact",
    "list_artifacts",
    "get_latest_artifact",
    "web_search",
    "browse_url",
    "browser_navigate",
    "browser_click",
    "browser_click_at",
    "browser_press_key",
    "browser_scroll",
    "browser_scroll_until_end",
    "browser_crawl_step",
    "browser_type",
    "browser_extract_links",
    "browser_click_next",
    "browser_screenshot",
    "browser_extract_text",
    "browser_wait",
    "browser_close",
    "research_queue_urls",
    "research_enqueue_from_crawl_step",
    "research_get_next",
    "research_store_summary",
    "research_get_all_summaries",
    "research_clear",
    "memory_list",
    "memory_search",
    "memory_wipe",
    "memory_add",
    "memory_delete",
    "mcp_list_tools",
    "mcp_run_tool",
    "list_mcp_servers",
    "learn_experience",
    "list_experiences",
    "run_background_mission",
    "dispatch_parallel_agents",
    "schedule_task",
    "schedule_daily_task",
    "get_scheduled_tasks",
    "cancel_scheduled_task",
    "optimize_skill",
    "archive_proactive_memory",
    "self_upgrade_summary",
    "read_user_identity",
    "update_user_identity",
    "gui_mouse_move",
    "gui_mouse_click",
    "gui_type_text",
    "gui_press_key",
    "gui_screenshot",
    "gui_send_screenshot",
    "gui_get_screen_size",
    "gui_analyze_screen",
    "gui_find_element",
    "gui_click_element",
    "gui_observe_transition",
    "gui_scroll_screen",
    "gui_read_text_at",
    "git_status",
    "git_diff",
    "git_log",
    "git_commit",
    "git_branch",
    "git_stash",
    "codebase_index",
    "codebase_search",
    "transcribe_audio",
    "generate_image",
    "enter_worktree",
    "exit_worktree",
    "list_worktrees",
    "todo_write",
    "todo_read",
    "ask_user_question",
    "enter_plan_mode",
    "exit_plan_mode",
    "refresh_mcp_tools",
    "wait_for_mcp_servers",
    "list_background_tasks",
    "browser_batch",
    "powershell",
    "edit_file_notebook",
    "lsp",
    "repl",
    "tool_search",
    "push_notification",
    "snooze",
    "remote_trigger",
    "request_teach_access",
    "teach_step",
    "terminal_env",
    "terminal_history",
    "process_manage",
    "dependency_graph",
    "detect_affected_tests",
    "analyze_call_graph",
    "trace_execution",
    "refactor_code",
    "validate_artifact",
    "long_running_job",
    "research_citations",
]

# Define all schemas in one place for the agent
TOOLS_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "report_completion",
            "description": "Report that your assigned sub-task is successfully complete. This ends your execution loop.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "summary": {"type": "string", "description": "Summary of changes made"}
                },
                "required": ["task_id", "summary"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "request_help",
            "description": "Report that you are confused, stuck, or blocked. This pauses your execution so the Manager can intervene or spawn a team discussion.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "reason": {"type": "string", "description": "Why you are stuck"},
                    "context": {"type": "string", "description": "Relevant file paths or errors"}
                },
                "required": ["task_id", "reason", "context"]
            }
        }
        },
        {
        "type": "function",
        "function": {
            "name": "spawn_worker",
            "description": "Spawn an isolated worker agent to handle a specific sub-task in the background. Useful for dividing and conquering.",
            "parameters": {
                "type": "object",
                "properties": {
                    "role": {"type": "string", "description": "The persona/role (e.g. 'Database Expert', 'Frontend Dev')"},
                    "objective": {"type": "string", "description": "Clear, detailed instructions for what the worker must accomplish."},
                    "swarm_id": {"type": "string", "description": "Optional Swarm ID when attaching this worker to an active swarm."},
                    "model": {"type": "string", "description": "Optional model override (e.g. 'openai/gpt-4o' or 'claude-3-5-sonnet-20241022')"}
                },
                "required": ["role", "objective"]
            }
        }
        },
        {
        "type": "function",
        "function": {
            "name": "check_workers",
            "description": "Check the status of all spawned workers. Use this to see if they are 'completed', 'running', or 'needs_help'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Maximum number of worker records to return (default 50)."}
                }
            }
        }
        },
        {
        "type": "function",
        "function": {
            "name": "spawn_team_discussion",
            "description": "Start a peer-to-peer chat room discussion among virtual experts to solve a complex problem or unblock a worker. Returns the full transcript of the debate.",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "The problem, context, and what needs to be decided."},
                    "roles": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of personas to invite (e.g. ['Security Expert', 'Stuck Backend Worker', 'Database Architect'])"
                    },
                    "max_rounds": {"type": "integer", "description": "Max turns they take to debate (default 3, max 5)"},
                    "model": {"type": "string", "description": "Optional model override (e.g. 'openai/gpt-4o' or 'claude-3-5-sonnet-20241022')"}
                },
                "required": ["topic", "roles"]
            }
        }
        },
        {
        "type": "function",
        "function": {
            "name": "cancel_all_workers",
            "description": "Forcefully cancel all currently running background workers. Use this if the team is stuck or producing errors.",
            "parameters": {"type": "object", "properties": {}}
        }
        },
        {
        "type": "function",
        "function": {
            "name": "spawn_swarm",
            "description": "Manager tool: Create a new asynchronous Swarm to tackle a complex objective. Spawns a 'Swarm Lead' who manages sub-workers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "objective": {"type": "string", "description": "The overall mission for the swarm."},
                    "roles": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of specialized roles needed (e.g. ['Researcher', 'Coder', 'Reviewer'])"
                    },
                    "model": {"type": "string", "description": "Optional model override (e.g. 'openai/gpt-4o' or 'claude-3-5-sonnet-20241022')"}
                },
                "required": ["objective", "roles"]
            }
        }
        },
        {
        "type": "function",
        "function": {
            "name": "broadcast_swarm_message",
            "description": "Worker tool: Broadcast a message to the shared swarm message bus.",
            "parameters": {
                "type": "object",
                "properties": {
                    "swarm_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "role": {"type": "string"},
                    "message": {"type": "string"}
                },
                "required": ["swarm_id", "task_id", "role", "message"]
            }
        }
        },
        {
        "type": "function",
        "function": {
            "name": "read_swarm_messages",
            "description": "Worker tool: Read messages from the swarm's message bus.",
            "parameters": {
                "type": "object",
                "properties": {
                    "swarm_id": {"type": "string"},
                    "limit": {"type": "integer"}
                },
                "required": ["swarm_id"]
            }
        }
        },
        {
        "type": "function",
        "function": {
            "name": "wait_for_swarm_message",
            "description": "Worker tool: Pause execution and wait until a message matching a regex pattern is broadcasted to the swarm.",
            "parameters": {
                "type": "object",
                "properties": {
                    "swarm_id": {"type": "string"},
                    "pattern": {"type": "string", "description": "Regex pattern to match in the broadcasted messages."},
                    "timeout_seconds": {"type": "integer", "description": "Max seconds to wait. Defaults to 300."}
                },
                "required": ["swarm_id", "pattern"]
            }
        }
        },
        {
        "type": "function",
        "function": {
            "name": "update_user_identity",
            "description": "Refine the structural Markdown document that defines the user's engineering style, project preferences, and unstated goals. Use this to ensure I adapt to the user's specific way of working.",
            "parameters": {
                "type": "object",
                "properties": {
                    "observations": {
                        "type": "string",
                        "description": "The full updated Markdown content of the identity file.",
                    }
                },
                "required": ["observations"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_user_identity",
            "description": "Read the Master User Identity profile to understand how to best tailor my reasoning and code to the user's specific style.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "optimize_skill",
            "description": "Rewrite an existing skill manual with new improvements.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "improvements": {"type": "string"},
                },
                "required": ["name", "improvements"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "archive_proactive_memory",
            "description": "Save a critical technical insight immediately.",
            "parameters": {
                "type": "object",
                "properties": {"insight": {"type": "string"}},
                "required": ["insight"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "self_upgrade_summary",
            "description": "Archive a structured summary of a self-upgrade (research, implementation, validation).",
            "parameters": {
                "type": "object",
                "properties": {
                    "feature_name": {"type": "string"},
                    "research_notes": {"type": "string"},
                    "implementation_notes": {"type": "string"},
                    "validation_notes": {"type": "string"},
                },
                "required": [
                    "feature_name",
                    "research_notes",
                    "implementation_notes",
                    "validation_notes",
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_task",
            "description": "Schedule a recurring autonomous task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_description": {"type": "string"},
                    "interval_minutes": {"type": "integer"},
                },
                "required": ["task_description", "interval_minutes"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_daily_task",
            "description": "Schedule a recurring autonomous task that runs every day.",
            "parameters": {
                "type": "object",
                "properties": {"task_description": {"type": "string"}},
                "required": ["task_description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_scheduled_tasks",
            "description": "List all active recurring tasks.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_scheduled_task",
            "description": "Stop and delete a recurring task by its ID.",
            "parameters": {
                "type": "object",
                "properties": {"cron_id": {"type": "integer"}},
                "required": ["cron_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "dispatch_parallel_agents",
            "description": "Spawn multiple specialized agents in parallel as tracked background tasks. Optionally wait for completion to return combined results.",
            "parameters": {
                "type": "object",
                "properties": {
                    "objectives": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "A list of specific instructions for each agent.",
                    },
                    "wait_for_completion": {
                        "type": "boolean",
                        "description": "If true, wait for all agents and return final outputs; otherwise return immediately with task IDs.",
                    },
                },
                "required": ["objectives"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_background_mission",
            "description": "Execute a highly complex task in the background.",
            "parameters": {
                "type": "object",
                "properties": {"objective": {"type": "string"}},
                "required": ["objective"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "learn_experience",
            "description": "Record a technical lesson or bug fix.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string"},
                    "error": {"type": "string"},
                    "resolution": {"type": "string"},
                },
                "required": ["task", "error", "resolution"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_experiences",
            "description": "List all technical lessons learned.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mcp_list_tools",
            "description": "List tools on an MCP server.",
            "parameters": {
                "type": "object",
                "properties": {"server_command": {"type": "string"}},
                "required": ["server_command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mcp_run_tool",
            "description": "Run an MCP tool.",
            "parameters": {
                "type": "object",
                "properties": {
                    "server_command": {"type": "string"},
                    "tool_name": {"type": "string"},
                    "tool_args": {"type": "object"},
                },
                "required": ["server_command", "tool_name", "tool_args"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_mcp_servers",
            "description": "List configured MCP servers, their connection status, and loaded tool counts.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "working_memory_set",
            "description": "Write a key-value scratchpad note for the current task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "value": {"type": "string"}
                },
                "required": ["key", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "working_memory_get",
            "description": "Read all working memory for the current task.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "working_memory_clear",
            "description": "Wipe scratchpad after task completes.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "consolidate_memories",
            "description": "Manually trigger episodic to semantic memory promotion.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_stats",
            "description": "Show tier counts, categories, and last consolidation.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_add",
            "description": "Remember a user fact.",
            "parameters": {
                "type": "object",
                "properties": {"fact": {"type": "string"}},
                "required": ["fact"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_delete",
            "description": "Delete a single specific memory by its unique ID (e.g., l3_1, l2_5).",
            "parameters": {
                "type": "object",
                "properties": {
                    "memory_id": {
                        "type": "string",
                        "description": "The ID of the memory to delete.",
                    }
                },
                "required": ["memory_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_list",
            "description": "Get a high-level summary of stored memory counts and the 10 most recent facts. Does NOT return all memories.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_search",
            "description": "Semantic search the permanent memory database for a specific keyword or question.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query, e.g., 'What is my name?' or 'TypeScript'",
                    }
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_wipe",
            "description": "Delete user memories.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "research_queue_urls",
            "description": "Add URLs to persistent queue.",
            "parameters": {
                "type": "object",
                "properties": {"urls": {"type": "array", "items": {"type": "string"}}},
                "required": ["urls"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "research_enqueue_from_crawl_step",
            "description": "Parse `browser_crawl_step` output, filter low-signal links, and enqueue high-quality URLs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "crawl_step_output": {"type": "string"},
                    "topic_hint": {"type": "string"},
                    "max_urls": {"type": "integer"},
                },
                "required": ["crawl_step_output"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "research_get_next",
            "description": "Get next URL from queue.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "research_store_summary",
            "description": "Store a site summary to disk with verified citation metadata and conflict detection.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "summary": {"type": "string"},
                    "title": {"type": "string", "description": "Optional page or article title."},
                    "published_date": {"type": "string", "description": "Optional verified ISO publication date (YYYY-MM-DD)."},
                    "author": {"type": "string", "description": "Optional author or publisher name."},
                },
                "required": ["url", "summary"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "research_get_all_summaries",
            "description": "Retrieve all source summaries.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "research_clear",
            "description": "Delete research state.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_navigate",
            "description": "Navigate live browser with SPA JS hydration support.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "wait_for_selector": {"type": "string", "description": "Optional CSS selector to wait for after initial page load."},
                    "wait_for_js": {"type": "boolean", "description": "Wait for SPA/JavaScript hydration before reading DOM (default: true)."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": "Click web element.",
            "parameters": {
                "type": "object",
                "properties": {"selector": {"type": "string"}},
                "required": ["selector"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click_at",
            "description": "Click (x, y) coordinates.",
            "parameters": {
                "type": "object",
                "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_press_key",
            "description": "Press a keyboard key.",
            "parameters": {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_scroll",
            "description": "Scroll page in multiple steps to load deeper content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "direction": {"type": "string", "enum": ["down", "up"]},
                    "pixels": {"type": "integer"},
                    "steps": {"type": "integer"},
                    "delay_seconds": {"type": "number"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_scroll_until_end",
            "description": "Auto-scroll until page height stops growing on infinite-scroll pages.",
            "parameters": {
                "type": "object",
                "properties": {
                    "max_rounds": {"type": "integer"},
                    "step_pixels": {"type": "integer"},
                    "settle_delay_seconds": {"type": "number"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_crawl_step",
            "description": "Run one crawl step: scroll to load content, extract links, optionally click next.",
            "parameters": {
                "type": "object",
                "properties": {
                    "link_limit": {"type": "integer"},
                    "same_domain": {"type": "boolean"},
                    "try_next": {"type": "boolean"},
                    "max_scroll_rounds": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_extract_links",
            "description": "Extract normalized links from current page for deep crawl/pagination.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer"},
                    "same_domain": {"type": "boolean"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click_next",
            "description": "Click a next/load-more control to go beyond the first page.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_type",
            "description": "Type into input field.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "text": {"type": "string"},
                    "press_enter": {"type": "boolean"},
                },
                "required": ["selector", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_screenshot",
            "description": "Screenshot current page.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_extract_text",
            "description": "Extract visible text.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_wait",
            "description": "Pause browser execution.",
            "parameters": {
                "type": "object",
                "properties": {"seconds": {"type": "number"}},
                "required": ["seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_close",
            "description": "Close browser session.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the internet for real-time information with source-quality ranking, publication-date verification, and stale-result warnings. MANDATORY for all factual questions about the present-day world (roles, prices, laws, status). Follow COPYRIGHT rules: paraphrase results, max 15-word quotes, one quote per source.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer", "description": "Maximum ranked results to return (default: 8)."},
                    "max_age_days": {"type": "integer", "description": "Optional freshness threshold in days; flags older sources as stale (0 disables)."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browse_url",
            "description": "Fetch and extract text content and structured article metadata from a specific URL. Useful for deep research after a search. Follow COPYRIGHT rules: paraphrase results, max 15-word quotes, one quote per source.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "include_metadata": {"type": "boolean", "description": "Prepend structured article metadata, publication date verification, and quality score (default: true)."},
                    "max_age_days": {"type": "integer", "description": "Optional freshness threshold in days to flag stale sources (0 disables)."},
                    "track_citation": {"type": "boolean", "description": "Automatically record the visited page in the research citation ledger (default: true)."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "develop_new_skill",
            "description": "Record skill manual.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["name", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_to_telegram",
            "description": "Upload file to user.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_artifact",
            "description": "Generate persistent deliverable.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "content": {"type": "string"},
                    "file_type": {"type": "string"},
                },
                "required": ["name", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_artifacts",
            "description": "List artifacts.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_latest_artifact",
            "description": "Upload the newest artifact file.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_mission",
            "description": "Initialize mission plan.",
            "parameters": {
                "type": "object",
                "properties": {
                    "objective": {"type": "string"},
                    "strategy": {"type": "string"},
                },
                "required": ["objective", "strategy"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_mission",
            "description": "Record mission progress.",
            "parameters": {
                "type": "object",
                "properties": {
                    "step_description": {"type": "string"},
                    "status": {
                        "type": "string",
                        "description": "Step status (default 'completed').",
                    },
                },
                "required": ["step_description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_mission",
            "description": "Read mission status.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_skills",
            "description": "List available skills.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_skill",
            "description": "Read skill manual.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_bash",
            "description": "Execute a one-shot shell command and return stdout/stderr. Has a 5-minute timeout. Best for quick, non-interactive commands (ls, cat, grep, git status). For commands that may take longer than 5 minutes (npx, npm install, large git clone, docker build, compilation), or that prompt for input (y/n), use terminal_start + terminal_send + terminal_read instead.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_start",
            "description": "Start a persistent interactive PTY terminal session. Returns a session_id you must save. Use this when you need to: (1) interact with prompts (y/n, passwords, menus), (2) run long-lived processes (servers, watchers), (3) maintain shell state across commands (cd, exports, virtualenvs), (4) use tools like ssh, docker exec, python REPL, node REPL. Always call terminal_stop when done.",
            "parameters": {
                "type": "object",
                "properties": {
                    "shell": {
                        "type": "string",
                        "description": "Shell binary to use (default: $SHELL or /bin/bash). Examples: /bin/bash, /bin/zsh, python3, node.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Working directory to start in.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_send",
            "description": "Send text input to an existing terminal session (like typing on a keyboard then pressing Enter). Use this to type commands, answer prompts (y/n), enter passwords, or send Ctrl sequences (use \\x03 for Ctrl-C, \\x04 for Ctrl-D). Set append_newline=false when sending raw keystrokes without Enter.",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "text": {"type": "string", "description": "Text to type. Use \\x03 for Ctrl-C, \\x04 for Ctrl-D, \\t for Tab."},
                    "append_newline": {"type": "boolean", "description": "If true (default), press Enter after typing. Set false for raw input like Ctrl-C."},
                    "read_after_send": {"type": "boolean", "description": "If true (default), read output after sending. Set false for fire-and-forget."},
                },
                "required": ["session_id", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_read",
            "description": "Read buffered output from a terminal session without sending any input. Use wait_seconds > 0 for slow commands (compilation, package install, test runs) to block until output appears instead of getting 'No new output'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "max_chars": {"type": "integer", "description": "Max characters to read (default: 30000)."},
                    "wait_seconds": {"type": "number", "description": "If > 0, poll until output appears or timeout. Useful for waiting on slow processes. Default 0 (instant read)."},
                },
                "required": ["session_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_list",
            "description": "List all active terminal sessions with their session_id, status (running/exited), shell, working directory, age, and PID. Use this to find existing sessions to reuse instead of starting new ones, or to identify sessions that need cleanup.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_stop",
            "description": "Stop and clean up an interactive terminal session. Always call this when you are done with a session to avoid resource leaks. Use force=true for hung processes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "force": {"type": "boolean", "description": "If true, use SIGKILL instead of SIGTERM."},
                },
                "required": ["session_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_interactive_run",
            "description": "Convenience: run a full interactive terminal flow in one call. Starts a session, sends a command, sends follow-up inputs (for prompts), reads all output, and optionally stops. Best for predictable multi-step interactions where you know all inputs upfront (e.g., npm init with known answers, apt install -y, configure scripts).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Initial command to run after session starts.",
                    },
                    "inputs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Follow-up input lines to send for interactive prompts.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Working directory.",
                    },
                    "shell": {
                        "type": "string",
                        "description": "Shell binary (default: $SHELL).",
                    },
                    "stop_after": {
                        "type": "boolean",
                        "description": "If true (default), stop the session after collecting output.",
                    },
                    "force_stop": {
                        "type": "boolean",
                        "description": "If true and stopping, use SIGKILL.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "adjust_rate_limiting",
            "description": "Adjust the LLM request rate limit (requests per minute). Set to 0 to disable.",
            "parameters": {
                "type": "object",
                "properties": {
                    "rpm_limit": {
                        "type": "integer",
                        "description": "The new requests per minute limit (e.g. 40). Set to 0 to disable rate limiting."
                    }
                },
                "required": ["rpm_limit"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace text in file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                },
                "required": ["path", "old_text", "new_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_file",
            "description": "Delete file.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "copy_file",
            "description": "Copy a file or directory.",
            "parameters": {
                "type": "object",
                "properties": {"src": {"type": "string"}, "dest": {"type": "string"}},
                "required": ["src", "dest"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_file",
            "description": "Move or rename a file or directory.",
            "parameters": {
                "type": "object",
                "properties": {"src": {"type": "string"}, "dest": {"type": "string"}},
                "required": ["src", "dest"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List the contents of a directory.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "make_dir",
            "description": "Create a new directory.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "file_info",
            "description": "Get metadata.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compact_conversation",
            "description": "Summarize the current conversation history to save context space while preserving key technical details and mission progress.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_in_file",
            "description": "Search regex in file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "pattern": {"type": "string"},
                },
                "required": ["path", "pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_mouse_move",
            "description": "Move the mouse cursor to a specific (x, y) coordinate. Use carefully on GUI interfaces.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "duration": {
                        "type": "number",
                        "description": "Duration of the movement in seconds",
                    },
                },
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_mouse_click",
            "description": "Click a mouse button, optionally at a specific (x, y) coordinate.",
            "parameters": {
                "type": "object",
                "properties": {
                    "button": {"type": "string", "enum": ["left", "right", "middle"]},
                    "clicks": {"type": "integer", "description": "Number of clicks"},
                    "x": {"type": "integer", "description": "Optional x coordinate to click at"},
                    "y": {"type": "integer", "description": "Optional y coordinate to click at"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_type_text",
            "description": "Type a string of characters using the keyboard.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "interval": {
                        "type": "number",
                        "description": "Seconds between each key press",
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_press_key",
            "description": "Press a single key or a hotkey combination (e.g., 'enter', 'ctrl+c').",
            "parameters": {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_screenshot",
            "description": "Take a screenshot and save it to the specified path.",
            "parameters": {
                "type": "object",
                "properties": {"save_path": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_send_screenshot",
            "description": "Take a screenshot of the current screen and send it directly to the UI as an artifact.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_get_screen_size",
            "description": "Get the screen resolution.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_analyze_screen",
            "description": "[PERCEPTION — CALL THIS FIRST] Capture a screenshot, run OCR, detect all visible UI elements with bounding boxes, generate a Set-of-Mark annotated image. Returns structured JSON with screen_size, windows, elements (id, text, type, bbox, center), screenshot_path, and annotated_path. You MUST call this BEFORE any GUI interaction to understand what is on screen.",
            "parameters": {
                "type": "object",
                "properties": {
                    "save_path": {
                        "type": "string",
                        "description": "Optional custom save path for screenshots",
                    },
                    "region": {
                        "type": "string",
                        "description": "Optional region to analyze as 'x,y,width,height'",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_find_element",
            "description": "[PERCEPTION] Find a GUI element by natural language description. Captures screenshot, runs OCR, fuzzy-matches description against detected text. Returns coordinates if found, or full list of visible elements if not — never guess.",
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "Natural language description of the element to find, e.g. 'File menu', 'Save button', 'URL bar'",
                    }
                },
                "required": ["description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_click_element",
            "description": "[GROUNDED ACTION] Perception-based click: finds an element by description using OCR, then clicks its center. Use this instead of gui_mouse_move+gui_mouse_click to avoid coordinate hallucination. Returns what was clicked and exact coordinates.",
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "What to click, e.g. 'File menu', 'OK button'",
                    },
                    "button": {"type": "string", "enum": ["left", "right", "middle"]},
                    "clicks": {
                        "type": "integer",
                        "description": "Number of clicks (1=single, 2=double)",
                    },
                },
                "required": ["description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_observe_transition",
            "description": "[VERIFICATION] Compare before/after screen states to detect what changed. Call this after any GUI action to verify the result instead of assuming what happened.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action_description": {
                        "type": "string",
                        "description": "What action was just performed",
                    },
                    "wait_seconds": {
                        "type": "number",
                        "description": "Seconds to wait before capturing 'after' state (default 1.0)",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_scroll_screen",
            "description": "[GROUNDED ACTION] Scroll and return what is now visible via OCR. Unlike blind scrolling, this tells you exactly what appeared on screen after scrolling.",
            "parameters": {
                "type": "object",
                "properties": {
                    "direction": {"type": "string", "enum": ["up", "down"]},
                    "amount": {
                        "type": "integer",
                        "description": "Scroll amount in notches (default 3)",
                    },
                    "region": {
                        "type": "string",
                        "description": "Optional region to analyze as 'x,y,width,height'",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gui_read_text_at",
            "description": "[PERCEPTION] OCR a specific screen region to read the exact text there. Use when you need to read text at known coordinates instead of guessing content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {
                        "type": "integer",
                        "description": "Left coordinate of region",
                    },
                    "y": {"type": "integer", "description": "Top coordinate of region"},
                    "width": {"type": "integer", "description": "Width of region"},
                    "height": {"type": "integer", "description": "Height of region"},
                },
                "required": ["x", "y", "width", "height"],
            },
        },
    },
    # ── Git Operations ──
    {
        "type": "function",
        "function": {
            "name": "git_status",
            "description": "Get the current git repository status: branch name, staged/modified/untracked files, and ahead/behind counts. Returns structured JSON.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_diff",
            "description": "Show the diff for modified files. Use `staged=true` to see staged changes. Optionally specify a path to diff a single file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional file path to diff",
                    },
                    "staged": {
                        "type": "boolean",
                        "description": "If true, show staged (cached) changes instead of working tree",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_log",
            "description": "Show recent commit history. Returns up to `count` commits (max 50).",
            "parameters": {
                "type": "object",
                "properties": {
                    "count": {
                        "type": "integer",
                        "description": "Number of commits to show (default 10, max 50)",
                    },
                    "oneline": {
                        "type": "boolean",
                        "description": "If true (default), use compact one-line format",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_commit",
            "description": "Create a git commit with the given message. Use `add_all=true` to stage all changes before committing.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Commit message"},
                    "add_all": {
                        "type": "boolean",
                        "description": "If true, run `git add -A` before committing",
                    },
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_branch",
            "description": "List, create, switch, or delete branches. Call with no name to list all branches.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Branch name (omit to list all)",
                    },
                    "switch": {
                        "type": "boolean",
                        "description": "If true, switch to the named branch",
                    },
                    "delete": {
                        "type": "boolean",
                        "description": "If true, delete the named branch",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_stash",
            "description": "Manage the git stash. Actions: list, push, pop, apply.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "push", "pop", "apply"],
                        "description": "Stash action (default: list)",
                    },
                    "message": {
                        "type": "string",
                        "description": "Optional message when pushing a stash",
                    },
                },
            },
        },
    },
    # ── Codebase RAG Operations ──
    {
        "type": "function",
        "function": {
            "name": "codebase_index",
            "description": "Recursively scans the workspace, generates embeddings for all code files, and indexes them in a local vector database for semantic search. Do this when the codebase changes significantly or before searching for the first time.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "codebase_search",
            "description": "Search the entire codebase using semantic similarity. Returns the top matching code chunks. Very useful for 'Where is X used?' or 'How does Y work?' questions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The semantic query, e.g. 'How is the LLM router initialized?'",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Number of results to return (default 5)",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "transcribe_audio",
            "description": "Transcribe an audio file (mp3, webm, wav, m4a, etc.) into text using the AI pipeline. Supports filenames from the uploads directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "Path to the audio file or just the filename if stored in artifacts/uploads."
                    }
                },
                "required": ["file_path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": "Generate an image from a text prompt, save it to artifacts, and send it back to the UI.",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Detailed image generation prompt."
                    }
                },
                "required": ["prompt"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "enter_worktree",
            "description": "Create and enter an isolated git worktree branch for safe feature development, experimentation, or bug fixing without touching the main working tree.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Optional name for the worktree. Generates a random name if omitted."},
                    "path": {"type": "string", "description": "Optional path to an existing worktree in this repository to enter."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "exit_worktree",
            "description": "Exit the active worktree session and restore the original working directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["keep", "remove"], "description": "'keep' preserves the worktree directory and branch. 'remove' deletes them."},
                    "discard_changes": {"type": "boolean", "description": "Required to force deletion if uncommitted changes exist in the worktree."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_worktrees",
            "description": "List all active git worktrees associated with the current repository.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "todo_write",
            "description": "Create and manage a structured task/todo list for your current session to track multi-step progress.",
            "parameters": {
                "type": "object",
                "properties": {
                    "todos": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": ["string", "integer"]},
                                "content": {"type": "string", "description": "Description of the task step"},
                                "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}
                            },
                            "required": ["content", "status"]
                        },
                        "description": "List of task steps. At most one task can be 'in_progress' at any time."
                    }
                },
                "required": ["todos"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "todo_read",
            "description": "Read the current session's structured task list and view completed/remaining steps.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "ask_user_question",
            "description": "Ask the user one or more clarifying or multiple-choice questions to gather requirements or make decisions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "questions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "question": {"type": "string", "description": "The question to ask"},
                                "options": {"type": "array", "items": {"type": "string"}, "description": "Selectable options (mark preferred with '(Recommended)')"},
                                "multi_select": {"type": "boolean", "description": "Whether multiple options can be selected"}
                            },
                            "required": ["question", "options"]
                        }
                    }
                },
                "required": ["questions"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "enter_plan_mode",
            "description": "Enter read-only Plan Mode to explore the codebase and formulate an implementation strategy safely before making changes.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "exit_plan_mode",
            "description": "Exit Plan Mode and submit your complete implementation plan for user review.",
            "parameters": {
                "type": "object",
                "properties": {
                    "plan": {"type": "string", "description": "Comprehensive markdown implementation plan"}
                },
                "required": ["plan"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "refresh_mcp_tools",
            "description": "Re-query connected MCP servers and dynamically update the available tool list without restarting the session.",
            "parameters": {
                "type": "object",
                "properties": {
                    "server": {"type": "string", "description": "Optional name of a specific MCP server to refresh. Omitting refreshes all."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "wait_for_mcp_servers",
            "description": "Wait for background MCP servers that are still connecting or initializing before continuing.",
            "parameters": {
                "type": "object",
                "properties": {
                    "servers": {"type": "array", "items": {"type": "string"}, "description": "Optional list of server names to wait for."},
                    "timeout": {"type": "number", "description": "Maximum seconds to wait (default: 10.0)"}
                }
            }
        }
    },

        {"type": "function", "function": {
            "name": "gui_focus_window",
            "description": "Focus and bring to the foreground a desktop window matching title, app name, or window ID (switching workspace if needed).",
            "parameters": {
                "type": "object",
                "properties": {
                    "window": {
                        "type": "string",
                        "description": "Window title, application class/name, or window ID to focus.",
                    }
                },
                "required": ["window"],
            },
        }},
        {"type": "function", "function": {
            "name": "gui_observe",
            "description": "Observe current screen windows (with active focus and workspace info) and accessibility/OCR elements before GUI actions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "window": {
                        "type": "string",
                        "description": "Optional window title, app name, or ID to focus and scope observation to.",
                    }
                },
            },
        }},
        {"type": "function", "function": {
            "name": "gui_find",
            "description": "Find a uniquely matching element from a fresh screen observation by label, coordinate, or accessibility element_id, optionally scoped to a target window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "window": {
                        "type": "string",
                        "description": "Optional window title, app name, or ID to focus and search within.",
                    },
                    "element_id": {
                        "type": "string",
                        "description": "Optional direct accessibility or canvas element ID from gui_observe (e.g. 'atspi-12', 'canvas-blender-viewport').",
                    },
                },
                "required": ["query"],
            },
        }},
        {"type": "function", "function": {
            "name": "gui_action",
            "description": "Observe, locate an element by query or element_id, send input (including canvas orbit/pan/zoom), then verify the visual and accessibility UI transition. Pass `window` when targeting a specific app window or disambiguating identical labels across windows.",
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string", "description": "Observed target label, accessibility/canvas element ID, or key name for press_key."},
                "action_type": {"type": "string", "enum": ["click", "double_click", "type", "scroll", "press_key", "drag", "orbit", "pan", "zoom"]},
                "window": {"type": "string", "description": "Optional window title, app name, or ID to focus and scope grounding to."},
                "element_id": {"type": "string", "description": "Optional direct accessibility or canvas element ID from gui_observe."},
                "action_args": {"type": "object", "properties": {
                    "text": {"type": "string"}, "key": {"type": "string"},
                    "button": {"type": "string", "enum": ["left", "right", "middle"]},
                    "clicks": {"type": "integer"}, "to_x": {"type": "integer"}, "to_y": {"type": "integer"},
                    "x": {"type": "integer"}, "y": {"type": "integer"},
                    "rel_x": {"type": "number"}, "rel_y": {"type": "number"},
                    "dx": {"type": "integer"}, "dy": {"type": "integer"},
                    "duration": {"type": "number", "minimum": 0},
                    "window": {"type": "string"},
                    "element_id": {"type": "string"},
                }, "additionalProperties": False},
            }, "required": ["query", "action_type"]},
        }},
    {
        "type": "function",
        "function": {
            "name": "list_background_tasks",
            "description": "List recent background tasks and their status (running, completed, failed).",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Maximum number of background tasks to return (default: 10)."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file_notebook",
            "description": "Replace, insert, or delete a cell in a Jupyter notebook (.ipynb file) by 0-indexed cell_number.",
            "parameters": {
                "type": "object",
                "properties": {
                    "notebook_path": {"type": "string", "description": "Path to the Jupyter notebook (.ipynb) file."},
                    "cell_number": {"type": "integer", "description": "0-indexed cell number to replace, insert at, or delete."},
                    "new_source": {"type": "string", "description": "New cell source content (required for replace and insert)."},
                    "cell_type": {"type": "string", "enum": ["code", "markdown", "raw"], "description": "Cell type (required when edit_mode is insert; optional for replace)."},
                    "edit_mode": {"type": "string", "enum": ["replace", "insert", "delete"], "description": "Operation mode: replace (default), insert, or delete."}
                },
                "required": ["notebook_path", "cell_number"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "lsp",
            "description": "Perform Language Server Protocol (LSP) code intelligence queries (definitions, references, hover, symbols, implementations, call hierarchy).",
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": [
                            "goToDefinition",
                            "findReferences",
                            "hover",
                            "documentSymbol",
                            "workspaceSymbol",
                            "goToImplementation",
                            "prepareCallHierarchy",
                            "incomingCalls",
                            "outgoingCalls",
                            "diagnostics"
                        ],
                        "description": "The LSP operation to perform."
                    },
                    "file_path": {"type": "string", "description": "File path to inspect (or workspace path for workspaceSymbol)."},
                    "line": {"type": "integer", "description": "1-based line number in the file (default: 1)."},
                    "character": {"type": "integer", "description": "1-based character offset in the line (default: 1)."},
                    "query": {"type": "string", "description": "Optional symbol name filter for workspaceSymbol or explicit symbol lookup."}
                },
                "required": ["operation", "file_path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_batch",
            "description": "Execute a sequence of browser actions in a single call, stopping immediately on the first error.",
            "parameters": {
                "type": "object",
                "properties": {
                    "actions": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Ordered list of browser tool step objects, each with a 'tool' name and its parameters."
                    }
                },
                "required": ["actions"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "repl",
            "description": "Execute code in a persistent in-process Python REPL (with direct access to registered Ciel tools) or a subprocess JavaScript interpreter.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Source code to execute."},
                    "language": {"type": "string", "enum": ["python", "javascript"], "description": "Interpreter language (default: python)."},
                    "reset": {"type": "boolean", "description": "Reset the persistent Python REPL namespace before executing."},
                    "timeout": {"type": "integer", "description": "Execution timeout in seconds (default: 30)."}
                },
                "required": ["code"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "tool_search",
            "description": "Search available built-in, plugin, and MCP tool schemas by keyword, '+required' terms, or 'select:tool_a,tool_b'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keyword query, '+required' filter, or 'select:tool1,tool2'."},
                    "max_results": {"type": "integer", "description": "Maximum number of matching tools to return (default: 5)."}
                },
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "push_notification",
            "description": "Send a single-line desktop/OS push notification and record it in the notification history.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Notification message text (normalized to a single line)."},
                    "title": {"type": "string", "description": "Notification title (default: 'Ciel')."},
                    "urgency": {"type": "string", "enum": ["low", "normal", "critical"], "description": "Urgency level (default: 'normal')."}
                },
                "required": ["message"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "snooze",
            "description": "Snooze proactive agent work for a bounded duration (60 to 3600 seconds) and schedule a wake-up task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "delay_seconds": {"type": "integer", "description": "Seconds to snooze (clamped to 60..3600)."},
                    "reason": {"type": "string", "description": "Short explanation for why the agent is snoozing."},
                    "prompt": {"type": "string", "description": "Optional wake-up prompt to execute when the snooze expires."}
                },
                "required": ["delay_seconds", "reason"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "remote_trigger",
            "description": "Manage and invoke scheduled/webhook triggers (list, get, create, update, run).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "get", "create", "update", "run"], "description": "Trigger operation to perform."},
                    "trigger_id": {"type": "string", "description": "Trigger ID (required for get, update, and run)."},
                    "body": {"type": "object", "description": "Trigger payload for create, update, or run."}
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "request_teach_access",
            "description": "Start a guided interactive teaching session for a target application and goal.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {"type": "string", "description": "Target application or interface name."},
                    "goal": {"type": "string", "description": "What the guided session will help the user accomplish."}
                },
                "required": ["app_name", "goal"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "teach_step",
            "description": "Present a single interactive guided step with an optional UI anchor and expected user action.",
            "parameters": {
                "type": "object",
                "properties": {
                    "instruction": {"type": "string", "description": "Clear instruction for the current step."},
                    "anchor": {"type": "string", "description": "Optional UI element label or selector to highlight."},
                    "expected_action": {"type": "string", "description": "Optional action expected from the user before advancing."},
                    "step_number": {"type": "integer", "description": "Optional 1-based index of the current step."},
                    "total_steps": {"type": "integer", "description": "Optional total number of steps in the teaching flow."}
                },
                "required": ["instruction"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "powershell",
            "description": "Execute a PowerShell command (pwsh or powershell) with persistent working directory tracking.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The PowerShell command or script block to execute."},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default: 120)."},
                    "description": {"type": "string", "description": "Optional short description of what the command does."}
                },
                "required": ["command"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_env",
            "description": "Manage persistent shell working directory, environment variables, and authorized workspace directories (e.g. ~/Music, ~/Downloads) across all terminal commands.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "get", "set", "unset", "set_cwd", "cd", "authorize_dir", "revoke_dir", "reset"],
                        "description": "Action to perform on persistent terminal state (default: 'list')."
                    },
                    "name": {"type": "string", "description": "Environment variable name (for get/set/unset) or directory path (for set_cwd/authorize_dir/revoke_dir)."},
                    "value": {"type": "string", "description": "Value to assign when action is 'set' or directory path for 'set_cwd'."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_history",
            "description": "Inspect, search, or replay persistent shell command history with recorded working directory, duration, and exit codes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "search", "replay", "clear"],
                        "description": "History action to execute (default: 'list')."
                    },
                    "command_id": {"type": "integer", "description": "Command ID to replay when action is 'replay' (0 replays most recent command)."},
                    "pattern": {"type": "string", "description": "Substring or regex pattern when action is 'search'."},
                    "limit": {"type": "integer", "description": "Maximum number of history entries to return (default: 20)."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "process_manage",
            "description": "Inspect running OS processes (command line, cwd, parent/child tree, listening ports) and reliably terminate or kill process trees.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "inspect", "terminate", "kill"],
                        "description": "Process operation to perform (default: 'list')."
                    },
                    "pid": {"type": "integer", "description": "Target process ID (required for 'inspect', 'terminate', and 'kill')."},
                    "name_filter": {"type": "string", "description": "Substring filter on process command line when action is 'list'."},
                    "signal_name": {"type": "string", "enum": ["TERM", "KILL", "INT", "HUP"], "description": "Signal to send for 'terminate' (default: 'TERM')."},
                    "include_children": {"type": "boolean", "description": "Whether to recursively terminate descendant child processes (default: true)."},
                    "wait_seconds": {"type": "number", "description": "Seconds to wait for graceful termination before escalating to SIGKILL (default: 2.0)."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "dependency_graph",
            "description": "Map cross-file dependencies across Python, Blender Python, JavaScript/TypeScript, and Shell files, including reverse dependents, transitive impact, and circular dependencies.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Workspace root directory or file path (default: '.')."},
                    "target_file": {"type": "string", "description": "Optional specific file to inspect direct imports, reverse dependents, and transitive impact."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "detect_affected_tests",
            "description": "Automatically detect test files and test_* functions affected by modified files or symbols using cross-file dependency and call-graph analysis, optionally running pytest.",
            "parameters": {
                "type": "object",
                "properties": {
                    "changed_files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of modified file paths (auto-detected from git status if omitted)."
                    },
                    "symbol": {"type": "string", "description": "Optional specific function or class symbol name that changed."},
                    "run_tests": {"type": "boolean", "description": "If true, automatically execute pytest on the detected affected test files."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_call_graph",
            "description": "Perform multi-hop caller/callee call-graph analysis and AST intra-procedural data-flow analysis (def-use chains, return provenance, unused variables, sensitive sinks).",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Source file path to analyze."},
                    "symbol": {"type": "string", "description": "Optional function, method, or class symbol name to focus on."},
                    "mode": {
                        "type": "string",
                        "enum": ["call_graph", "data_flow", "both"],
                        "description": "Analysis mode: 'call_graph', 'data_flow', or 'both' (default: 'both')."
                    },
                    "depth": {"type": "integer", "description": "Maximum multi-hop traversal depth for callers/callees (default: 3)."}
                },
                "required": ["file_path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "trace_execution",
            "description": "Run a Python script or function expression under runtime line tracing (`sys.settrace`) and map executed lines, calls, local variable changes, return values, and exceptions back to exact `file:line` source locations.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Path to the Python file to trace."},
                    "entry_expr": {"type": "string", "description": "Optional Python expression to evaluate after loading target (e.g. 'compute(5, 10)')."},
                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional command-line arguments passed in sys.argv."
                    },
                    "max_events": {"type": "integer", "description": "Maximum trace events to capture (default: 200)."}
                },
                "required": ["target"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "refactor_code",
            "description": "Perform safe automated code refactoring ('rename_symbol', 'batch_edit', 'extract_function', 'rollback', 'list_checkpoints') with pre-edit checkpoints, syntax validation, optional test runs, and automatic rollback on failure.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["rename_symbol", "batch_edit", "extract_function", "rollback", "list_checkpoints"],
                        "description": "Refactoring operation to perform."
                    },
                    "file_path": {"type": "string", "description": "Target file or workspace directory path (default: '.')."},
                    "symbol": {"type": "string", "description": "Existing symbol name to rename (for 'rename_symbol')."},
                    "new_name": {"type": "string", "description": "New identifier name (for 'rename_symbol' or 'extract_function')."},
                    "edits": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "file_path": {"type": "string"},
                                "old_text": {"type": "string"},
                                "new_text": {"type": "string"}
                            }
                        },
                        "description": "List of atomic `{file_path, old_text, new_text}` replacements for 'batch_edit'."
                    },
                    "start_line": {"type": "integer", "description": "1-based start line for 'extract_function'."},
                    "end_line": {"type": "integer", "description": "1-based end line for 'extract_function'."},
                    "checkpoint_id": {"type": "string", "description": "Optional checkpoint ID to restore when action is 'rollback'."},
                    "verify_tests": {"type": "boolean", "description": "If true, run affected pytest tests after refactoring and auto-rollback if any fail."}
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "validate_artifact",
            "description": "Validate a generated file across 9 checks: file existence, file-size plausibility, format and MIME type, internal structure, renderability, corruption detection, metadata validation, dependency validation, and reopenability in the target application.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the generated file to validate."},
                    "expected_type": {"type": "string", "description": "Optional expected file extension or MIME type (e.g. 'png', 'pdf', 'blend', 'obj', 'docx')."},
                    "min_size_bytes": {"type": "integer", "description": "Optional minimum plausible file size override in bytes."},
                    "max_size_bytes": {"type": "integer", "description": "Optional maximum allowed file size in bytes (0 uses default 2GB ceiling)."},
                    "check_render": {"type": "boolean", "description": "Verify raster/page/3D renderability and non-blank visual output (default: true)."},
                    "check_reopen": {"type": "boolean", "description": "Verify reopenability in the target application or parser (e.g. headless Blender for .blend files, default: true)."},
                    "check_dependencies": {"type": "boolean", "description": "Verify linked external assets such as .mtl/textures for .obj, .bin/textures for .gltf, and local assets for .html/.svg (default: true)."}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "long_running_job",
            "description": "Manage autonomous long-running execution for Blender renders, Blender builds, downloads, package installs, and test suites with durable state, live progress reporting, checkpointing, automatic retry with failure diagnosis, crash recovery, log summarization, artifact verification, and completion notifications.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["start", "status", "list", "logs", "wait", "retry", "resume", "recover", "checkpoint", "cancel"],
                        "description": "Operation to perform on long-running jobs (default: 'list')."
                    },
                    "job_id": {"type": "string", "description": "Target job ID for status, logs, wait, retry, resume, checkpoint, or cancel."},
                    "command": {"type": "string", "description": "Shell command to execute when action is 'start'."},
                    "name": {"type": "string", "description": "Optional human-readable label for the job."},
                    "kind": {
                        "type": "string",
                        "enum": ["auto", "blender_render", "blender_build", "download", "install", "test_suite", "custom"],
                        "description": "Job domain kind for specialized progress parsing, checkpointing, and failure diagnosis (default: 'auto')."
                    },
                    "cwd": {"type": "string", "description": "Optional working directory for the job."},
                    "expected_artifacts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of expected output file paths to automatically verify via 9-point artifact validation when the job finishes."
                    },
                    "max_retries": {"type": "integer", "description": "Maximum automatic diagnostic retries on recoverable failure or crash (default: 2)."},
                    "checkpoint_data": {"type": "object", "description": "Optional checkpoint state dictionary to persist or initialize."},
                    "timeout_seconds": {"type": "number", "description": "Maximum seconds to wait when action is 'wait' (default: 30.0)."},
                    "notify": {"type": "boolean", "description": "Emit a completion notification when the job finishes (default: true)."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "research_citations",
            "description": "Inspect the persistent citation ledger, format a verified bibliography with publication dates and source-quality tiers, or verify a claim against non-stale tracked sources.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "bibliography", "get", "verify_claim"],
                        "description": "Citation ledger operation (default: 'list')."
                    },
                    "url": {"type": "string", "description": "Target source URL when action is 'get'."},
                    "claim": {"type": "string", "description": "Factual statement or claim to verify against tracked sources when action is 'verify_claim'."}
                }
            }
        }
    },
    ]

# The V1 perception helpers remain callable for existing integrations, while the
# model uses the transactional observe/find/action interface.
_RETIRED_GUI_TOOL_NAMES = {
    "gui_analyze_screen", "gui_find_element", "gui_click_element",
    "gui_observe_transition", "gui_scroll_screen", "gui_read_text_at",
    "gui_mouse_scroll", "gui_mouse_drag",
}
TOOLS_SCHEMAS = [s for s in TOOLS_SCHEMAS if s["function"]["name"] not in _RETIRED_GUI_TOOL_NAMES]
__all__.extend(["gui_observe", "gui_find", "gui_action", "gui_focus_window"])

# Append any dynamically loaded plugin schemas
if PLUGIN_SCHEMAS:
    TOOLS_SCHEMAS.extend(PLUGIN_SCHEMAS)

# Strip browser tool schemas if camoufox is not installed
if not _BROWSER_AVAILABLE:
    _BROWSER_TOOL_NAMES = {
        "browser_batch",
        "browser_navigate", "browser_click", "browser_click_at", "browser_close",
        "browser_crawl_step", "browser_click_next", "browser_extract_text",
        "browser_extract_links", "browser_press_key", "browser_screenshot",
        "browser_scroll", "browser_scroll_until_end", "browser_type", "browser_wait",
    }
    TOOLS_SCHEMAS = [s for s in TOOLS_SCHEMAS if s.get("function", {}).get("name") not in _BROWSER_TOOL_NAMES]
else:
    _BROWSER_TOOL_NAMES = set()

if not _GUI_AVAILABLE:
    _GUI_TOOL_NAMES = {
        "gui_mouse_move", "gui_mouse_click", "gui_type_text", "gui_press_key",
        "gui_screenshot", "gui_send_screenshot", "gui_get_screen_size",
        "gui_observe", "gui_find", "gui_action", "gui_focus_window",
        "gui_analyze_screen", "gui_find_element", "gui_click_element",
        "gui_observe_transition", "gui_scroll_screen", "gui_read_text_at",
    }
    TOOLS_SCHEMAS = [
        s for s in TOOLS_SCHEMAS
        if s.get("function", {}).get("name") not in _GUI_TOOL_NAMES
    ]
else:
    _GUI_TOOL_NAMES = set()


def validate_tool_schema_alignment() -> dict:
    """Return schema/handler drift so startup checks and tests can catch it."""
    from tools.registry import TOOL_REGISTRY

    lazy_tool_names = {"codebase_index", "codebase_search"}
    schema_names = {
        schema.get("function", {}).get("name")
        for schema in TOOLS_SCHEMAS
        if schema.get("function", {}).get("name")
    }
    handler_names = (
        set(TOOL_REGISTRY)
        | set(PLUGIN_HANDLERS)
        | {"compact_conversation"}
        | lazy_tool_names
    )
    handler_names -= _BROWSER_TOOL_NAMES | _GUI_TOOL_NAMES | _RETIRED_GUI_TOOL_NAMES
    return {
        "schemas_without_handlers": sorted(schema_names - handler_names),
        "handlers_without_schemas": sorted(handler_names - schema_names),
    }


_TOOL_SCHEMA_DRIFT = validate_tool_schema_alignment()
if _TOOL_SCHEMA_DRIFT["schemas_without_handlers"] or _TOOL_SCHEMA_DRIFT["handlers_without_schemas"]:
    from tools.base import audit_log

    audit_log("tool_schema_alignment", _TOOL_SCHEMA_DRIFT, "error", "Tool schema drift detected")
