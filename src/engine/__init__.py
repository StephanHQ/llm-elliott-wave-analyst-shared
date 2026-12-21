"""
src/engine/__init__.py — Re-export all public symbols.

Every existing import like `from src.engine import load_prior, call_claude`
continues to work unchanged.
"""

from .store import (
    load_prior,
    load_last_output,
    load_tf_cache,
    save_tf_cache,
    save_run,
    clear_prior,
    store_path_for,
)
from .cascade_store import (
    init_cascade_progress,
    append_cascade_step,
    mark_cascade_failed,
    assemble_final_output,
    clear_cascade_progress,
    get_cascade_status,
)
from .history import (
    save_history,
    load_trade_history,
    print_trade_history,
)
from .delta import (
    detect_run_mode,
    merge_delta_output,
    merge_cascade_scenarios,
)
from .validation import (
    validate_rr,
    validate_entry_zone,
    post_process_signals,
)
from .payload import (
    build_payload,
    build_cascade_step_payload,
    build_context_entry,
)
from .claude import (
    load_system_prompt,
    call_claude,
    call_claude_tier_step,
    validate_cascade_step_output,
)
from .display import (
    display,
)
from .telegram import (
    generate_telegram_message,
)
from .cost import (
    log_cost,
    print_cost_summary,
)