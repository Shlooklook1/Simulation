"""
All input data of the model (tables from the project spec) and modelling constants.

Time unit: minutes. Every simulated day runs on its own clock where 0 = 10:00
and 750 = 22:30. Negative times are possible (a group that arrives before 10:00).
"""

# --------------------------------------------------------------------------
# Calendar
# --------------------------------------------------------------------------
DAYS = 7
OPEN, CLOSE = 0, 750                    # 10:00 .. 22:30
SLOTS = [75 * i for i in range(10)]     # 10:00, 11:15, ..., 21:15
SHIFTS = {"morning": (0, 420), "evening": (300, 750)}   # 10:00-17:00, 15:00-22:30

# Day index 0..6 = Sunday..Saturday -> day type used by DEMAND and OPERATORS
DAY_TYPE = ["sun_wed", "sun_wed", "sun_wed", "sun_wed", "thu", "fri", "sat"]
DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
SLOT_LABELS = [f"{10 + s // 60:02d}:{s % 60:02d}" for s in SLOTS]

# --------------------------------------------------------------------------
# Rooms (Table 1): name, difficulty, min participants, max participants
# --------------------------------------------------------------------------
ROOMS = [
    ("bank",    "easy",   2, 5),   # Bank Robbers
    ("mansion", "medium", 2, 7),   # Mansion Mystery
    ("prison",  "medium", 2, 6),   # Crocodile Prison
    ("lab",     "hard",   3, 8),   # Secret Lab
    ("gauss",   "hard",   3, 6),   # Gauss's Curse
]
DIFFICULTIES = ["easy", "medium", "hard"]

# --------------------------------------------------------------------------
# Groups
# --------------------------------------------------------------------------
# Table 2: probability of group size, and solve-time multiplier by group size
SIZE_P = {2: .10, 3: .20, 4: .30, 5: .20, 6: .15, 7: .03, 8: .02}
SIZE_F = {2: 1.2, 3: 1.1, 4: 1.0, 5: .95, 6: .9, 7: .85, 8: .8}

# Table 4: skill level probability, and preferred difficulty given the skill
SKILL_P = {"beginner": .45, "experienced": .35, "expert": .20}
PREF_P = {
    "beginner":    {"easy": .50, "medium": .35, "hard": .15},
    "experienced": {"easy": .20, "medium": .60, "hard": .20},
    "expert":      {"easy": .10, "medium": .30, "hard": .60},
}

# Table 7: independence level (independent of skill)
INDEP_P = {"low": .30, "medium": .45, "high": .25}          # share of groups
REQUEST_RANGE = {"low": (5, 9), "medium": (10, 15), "high": (16, 22)}  # U(a,b) min until own hint request
ACCEPT_P = {"low": .70, "medium": .50, "high": .30}          # P(accept an offered hint)

# Table 3: mean number of booking requests (Poisson lambda) per slot.
# DEMAND[day_type][i] is the lambda for SLOTS[i]
DEMAND = {
    "sun_wed": (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 2.5, 4.0, 4.0, 3.5),
    "thu":     (1.5, 1.8, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 4.5, 4.0),
    "fri":     (3.0, 3.5, 4.0, 4.5, 4.5, 4.5, 4.5, 4.5, 4.0, 3.5),
    "sat":     (3.5, 4.0, 4.5, 4.5, 4.5, 4.0, 4.0, 4.0, 3.5, 3.0),
}

# Table 5: number of operators per shift
OPERATORS = {
    "sun_wed": {"morning": 2, "evening": 2},
    "thu":     {"morning": 2, "evening": 3},
    "fri":     {"morning": 3, "evening": 3},
    "sat":     {"morning": 3, "evening": 3},
}

# --------------------------------------------------------------------------
# Game
# --------------------------------------------------------------------------
GAME_LIMIT = 60                 # minutes per game
SOLVE_SPREAD = (0.8, 1.2)       # stage time ~ U(0.8, 1.2) * mean * SIZE_F
# Table 6: (difficulty, skill) -> mean solve time of (stage1, stage2, stage3)
STAGE_MEAN = {
    ("easy",   "beginner"):    (20, 28, 22),
    ("easy",   "experienced"): (16, 23, 18),
    ("easy",   "expert"):      (13, 18, 14),
    ("medium", "beginner"):    (27, 37, 29),
    ("medium", "experienced"): (22, 30, 24),
    ("medium", "expert"):      (17, 24, 19),
    ("hard",   "beginner"):    (33, 47, 36),
    ("hard",   "experienced"): (27, 38, 30),
    ("hard",   "expert"):      (21, 30, 24),
}

# --------------------------------------------------------------------------
# Hints
# --------------------------------------------------------------------------
OFFER_AFTER = (10, 15, 12)      # first offer check per stage (minutes into the stage)
REOFFER = 5                     # next check after a refused offer
HINT_TRI = (0.5, 1, 5)          # hint duration ~ Tri(min, mode, max)
HINT_SPEEDUP = 0.5              # remaining stage time is multiplied by this after a hint

# --------------------------------------------------------------------------
# Operator tasks
# --------------------------------------------------------------------------
ARRIVE_BEFORE = 10              # groups are asked to arrive 10 min before their slot
ARRIVAL_SD = 10                 # deviation ~ N(0, 10^2)
BRIEF_RANGE = (4, 7)            # briefing ~ U(4, 7)
PREP_RANGE = (10, 20)           # room preparation ~ U(10, 20)
PREP_RESUME_PENALTY = 1         # +1 min each time an interrupted preparation is resumed

# --------------------------------------------------------------------------
# Experiment
# --------------------------------------------------------------------------
N_WEEKS = 50
SEED = 2026
