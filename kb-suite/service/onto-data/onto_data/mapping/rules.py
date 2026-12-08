"""The mapping engine's thresholds and weights, in one place and in plain words.

「拿不准」 means the mapping takes effect but is shown in yellow (``pending``) until a person confirms it.
The engine would rather ask than guess: anything not clearly decided by these rules is ``pending``.
"""

# ---- attribute → column ----
# a column is a candidate for an attribute at this score or above; below it the attribute is ``missing``
ATTR_CANDIDATE_MIN = 0.45
# ``auto`` needs: top score ≥ ATTR_AUTO_MIN, lead over the runner-up ≥ LEAD_MIN, and compatible types
ATTR_AUTO_MIN = 0.80
# a primary-table column wins over a better column elsewhere unless that one leads by LEAD_MIN
PREFER_PRIMARY_WITHIN = 0.15
# score = text similarity × (TYPE_BASE + TYPE_WEIGHT × type compatibility)
TYPE_BASE = 0.85
TYPE_WEIGHT = 0.15
# a declared unit (m³/h) found in the column comment
UNIT_BONUS = 0.05

# ---- object → table ----
# primary score = NAME_W × name similarity + COVER_W × attribute coverage + IDENT_W × identity on a unique column
OBJECT_NAME_W = 0.45
OBJECT_COVER_W = 0.40
OBJECT_IDENT_W = 0.15
OBJECT_MIN = 0.35
# a non-primary table is considered for an object at this name similarity or above
DETAIL_NAME_MIN = 0.30

# ---- join keys (detail tables and relations) ----
# column pairs are considered as join keys at this naming evidence or above
JOIN_NAME_MIN = 0.60
# score = (JOIN_NAME_W × naming evidence + JOIN_INCLUSION_W × measured inclusion) × cardinality factor
JOIN_NAME_W = 0.55
JOIN_INCLUSION_W = 0.45
# the side every row must find exactly one partner on is not unique: one row of it pairs with many
FANOUT_FACTOR = 0.60
JOIN_MIN = 0.35
# ``auto`` needs: declared foreign key, or all of: unique on the one side, inclusion ≥ INCLUSION_AUTO_MIN,
# measured (not naming only), lead over the runner-up ≥ LEAD_MIN, and no fan-out seen by the trial query.
INCLUSION_AUTO_MIN = 0.95
# distinct keys sampled from the many side for the inclusion measurement (the other side is never limited)
INCLUSION_SAMPLE = 1000
JOIN_CANDIDATES_MEASURED = 4

# ---- shared ----
LEAD_MIN = 0.15
CANDIDATES_KEPT = 3
# rows sampled per table for value shapes and the model prompt
SAMPLE_ROWS = 5

# ---- graph (labels and relationship types) ----
GRAPH_MIN = 0.60
GRAPH_AUTO_MIN = 0.90
