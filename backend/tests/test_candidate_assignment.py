"""Item/view grouping never mixes planned classes or silently changes allocations."""

from collections import Counter

import pytest

from app.platform.planning.planning_intelligence import (
    assigned_class,
    candidate_class,
    candidate_parameters,
)


def test_single_view_class_assignment_retains_existing_order_and_allocation():
    classes = ["cup", "bottle"]
    for allocation in ({}, {"cup": 3, "bottle": 1}):
        params = {"class_allocation": allocation}
        assert [candidate_class(classes, i, params) for i in range(12)] == [
            assigned_class(classes, i, allocation) for i in range(12)
        ]


def test_views_of_each_item_have_the_same_class_without_claiming_identity():
    classes = ["cup", "bottle"]
    params = {"views": ["front", "left", "back", "right"]}
    result = [candidate_class(classes, i, params) for i in range(8)]
    assert result == ["cup"] * 4 + ["bottle"] * 4
    for item in range(2):
        candidates = [candidate_parameters(params, i) for i in range(item * 4, (item + 1) * 4)]
        assert {candidate["item_index"] for candidate in candidates} == {item}
        assert [candidate["view_name"] for candidate in candidates] == params["views"]


def test_image_scaled_class_allocation_is_preserved_at_item_boundaries():
    params = {"views": ["front", "back"], "class_allocation": {"cup": 6, "bottle": 2}}
    result = [candidate_class(["cup", "bottle"], i, params) for i in range(8)]
    assert Counter(result) == {"cup": 6, "bottle": 2}
    assert all(result[i] == result[i + 1] for i in range(0, 8, 2))


def test_one_partial_item_is_last_and_does_not_steal_another_class_view():
    params = {"views": ["front", "back"], "class_allocation": {"cup": 3, "bottle": 2}}
    result = [candidate_class(["cup", "bottle"], i, params) for i in range(5)]
    assert result == ["cup", "cup", "bottle", "bottle", "cup"]
    assert Counter(result) == {"cup": 3, "bottle": 2}


def test_incompatible_partial_allocations_fail_before_model_input_is_created():
    params = {"views": ["front", "back"], "class_allocation": {"cup": 3, "bottle": 1}}
    with pytest.raises(ValueError, match="complete view groups"):
        candidate_class(["cup", "bottle"], 0, params)


def test_item_allocation_can_exclude_a_class_and_repeat_deterministically():
    params = {"views": ["front", "back"], "class_allocation": {"cup": 0, "bottle": 4}}
    assert [candidate_class(["cup", "bottle"], i, params) for i in range(12)] == ["bottle"] * 12
