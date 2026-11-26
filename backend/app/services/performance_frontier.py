"""Keep the price and performance frontier for one comparable workload."""


def performance_frontier(options, *, cost, fps):
    """Return options with strictly improving FPS as their known cost grows."""
    ordered = sorted(options, key=lambda option: (cost(option), -fps(option)))
    best_fps = float("-inf")
    frontier = []
    for option in ordered:
        value = fps(option)
        if value > best_fps:
            frontier.append(option)
            best_fps = value
    return frontier
