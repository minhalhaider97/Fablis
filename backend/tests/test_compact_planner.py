import io
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from PIL import Image

from app.platform.planning import planner
from app.platform.planning.compact import (
    CompactIntent,
    build_proposal,
    parse_intent,
    request_body,
    try_compact,
)


def settings():
    return SimpleNamespace(planner_graph_mode='enabled', planner_api_key='test', planner_model='test-vision', planner_provider='groq', planner_base_url='https://planner.invalid/v1')


def adapters():
    return {'diffusers_t2i': {'enabled': True, 'capabilities': {'modes': ['create']}}, 'diffusers_img2img': {'enabled': True, 'capabilities': {'modes': ['vary']}}, 'diffusers_ip_adapter': {'enabled': True, 'capabilities': {'modes': ['create']}}}


def intent():
    return {'supported': True, 'policy_allowed': True, 'classes': [{'name': 'dumbbell rack'}], 'target_count': 3, 'required_attributes': ['gym interior'], 'reference_role': 'inspiration', 'variations': {'custom': [{'name': 'camera angle', 'values': ['front', 'side', 'oblique']}]}}


def observation():
    return {'description': 'Metal rack with dumbbells', 'visible_attributes': ['metal frame'], 'camera': 'front', 'lighting': 'even', 'background': 'gym', 'regions': [], 'uncertainty': []}


def test_explicit_positive_class_recovers_hallucinated_negative_polarity():
    data = {**intent(), 'classes': [{'name': 'apple', 'presence': 'absent', 'absent_targets': ['apple']}]}
    payload = {'choices': [{'message': {'content': json.dumps(data)}}]}
    result = parse_intent(payload, 'Generate an apple photograph. Class apple. No text or logos.')
    assert result.classes[0].presence == 'present'
    assert result.classes[0].absent_targets == []
    with pytest.raises(ValueError, match='Negative classes require'):
        parse_intent(payload, 'Class apple: negative scene without apples.')
    data['classes'][0]['description'] = 'A scene with no apple present'
    payload['choices'][0]['message']['content'] = json.dumps(data)
    assert parse_intent(payload, 'Class apple (negative class).').classes[0].presence == 'absent'


def test_compact_reference_plan_uses_two_small_calls(monkeypatch):
    buffer = io.BytesIO()
    Image.new('RGB', (16,16)).save(buffer, format='PNG')
    ref = {'id': uuid4(), 'filename': 'rack.png', 'bytes': buffer.getvalue()}
    calls = []
    outputs = iter([intent(), observation()])
    def post(client, url, **kwargs):
        calls.append(kwargs['json'])
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(next(outputs))}}], 'usage': {'prompt_tokens': 100, 'completion_tokens': 100}})
    monkeypatch.setattr(httpx.Client, 'post', post)
    monkeypatch.setattr(planner, 'get_settings', settings)
    proposal, _ = planner.propose('Generate dumbbell racks in different gyms and angles', [ref], adapters(), {'target_count': 3, 'label_type': 'classification'}, _graph_bypass=True)
    assert len(calls) == 1  # No external reference inference when local VLM is disabled.
    assert len(json.dumps(calls[0])) < 2500
    assert calls[0]['max_completion_tokens'] == 1200
    assert proposal.task_spec.target_count == 3
    assert proposal.reference_analysis == []
    assert proposal.strategy.reference_mode == 'descriptive'
    assert 'gym interior' in proposal.stages[0].params['prompt']
    assert proposal.task_spec.variations.custom[0].values == ['front','side','oblique']


def test_required_pixel_conditioning_not_silently_downgraded():
    ref = {'id': uuid4()}
    data = {**intent(), 'pixel_conditioning_required': True}
    proposal = build_proposal(CompactIntent.model_validate(data), 'Create similar racks', [ref], [{'asset_id': str(ref['id']), **observation()}], adapters(), {})
    assert proposal.stages[0].adapter_id == 'diffusers_ip_adapter'
    assert proposal.strategy.reference_mode == 'image_conditioned'
    assert proposal.stages[0].params['source_asset_id'] == str(ref['id'])


def test_source_variation_uses_img2img_without_substituting_appearance_adapter():
    ref = {'id': uuid4()}
    data = {**intent(), 'reference_role': 'source', 'pixel_conditioning_required': True}
    proposal = build_proposal(CompactIntent.model_validate(data), 'Vary this source', [ref], [], adapters(), {})
    assert proposal.stages[0].adapter_id == 'diffusers_img2img'
    assert proposal.stages[0].type == 'vary'


def test_explicit_structure_reference_uses_registered_controlnet_without_text_downgrade():
    ref = {'id': uuid4()}
    registry = {**adapters(), 'diffusers_controlnet': {
        'enabled': False, 'capabilities': {'modes': ['create']},
    }}
    data = {**intent(), 'reference_role': 'structure'}
    blocked = build_proposal(CompactIntent.model_validate(data), 'Use this layout', [ref], [], registry, {})
    assert blocked.stages[0].adapter_id == 'diffusers_t2i'
    assert blocked.stages[0].params['approximate_reference_transfer']
    assert not blocked.stages[0].params['semantic_reference_approved']
    registry['diffusers_controlnet']['enabled'] = True
    proposal = build_proposal(
        CompactIntent.model_validate(data), 'Use this layout', [ref], [], registry, {},
    )
    assert proposal.stages[0].adapter_id == 'diffusers_controlnet'
    assert proposal.strategy.reference_mode == 'image_conditioned'
    assert proposal.stages[0].params['source_asset_id'] == str(ref['id'])


@pytest.mark.parametrize('region', [None, [.1, .2, .3, .4]])
def test_local_edit_uses_inpainting_and_never_invents_a_region(region):
    ref = {'id': uuid4()}
    registry = {**adapters(), 'diffusers_inpaint': {
        'enabled': True, 'capabilities': {'modes': ['edit']},
    }}
    data = {**intent(), 'reference_role': 'source', 'generation_mode': 'edit'}
    proposal = build_proposal(
        CompactIntent.model_validate(data), 'Edit this object', [ref], [], registry,
        {'edit_region': region} if region else {},
    )
    stage = proposal.stages[0]
    assert proposal.task_spec.operation == 'edit'
    assert stage.type == 'edit' and stage.adapter_id == 'diffusers_inpaint'
    assert stage.params['source_asset_id'] == str(ref['id'])
    if region:
        assert stage.params['region'] == region
        assert not stage.params.get('region_confirmed')
    else:
        assert 'region' not in stage.params and 'compilation_blocker' in stage.params


def test_text_only_and_explicit_override():
    data = {**intent(), 'reference_role': 'none'}
    proposal = build_proposal(CompactIntent.model_validate(data), 'Generate racks', [], [], adapters(), {'target_count': 5})
    assert proposal.task_spec.target_count == 5
    assert proposal.strategy.reference_mode == 'none'
    assert proposal.reference_analysis == []


def test_cloudflare_global_edit_preserves_source_and_local_edit_keeps_inpainting():
    ref = {"id": uuid4()}
    registry = adapters()
    registry["diffusers_img2img"].update(
        enabled=True, fallback_provider="cloudflare_workers_ai"
    )
    registry["diffusers_inpaint"] = {"enabled": False, "capabilities": {"modes": ["edit"]}}
    data = {
        **intent(),
        "reference_role": "source",
        "reference_purpose": "source_edit",
        "generation_mode": "edit",
    }
    parsed = CompactIntent.model_validate(data)
    proposal = build_proposal(parsed, "Relight the entire scene", [ref], [], registry, {})
    assert proposal.task_spec.operation == "edit"
    assert proposal.stages[0].adapter_id == "diffusers_img2img"
    assert proposal.stages[0].params["source_asset_id"] == str(ref["id"])
    blocked = build_proposal(parsed, "Relight only this region", [ref], [], registry,
                             {"edit_region": [.1, .1, .25, .25]})
    assert blocked.stages[0].adapter_id == 'diffusers_inpaint'
    assert blocked.stages[0].params['compilation_blocker']


@pytest.mark.parametrize('label_type', ['bbox', 'mask'])
def test_annotation_instructions_are_not_rendered_into_scene(label_type):
    annotation = 'object detection bounding box for the apple visible' if label_type == 'bbox' else 'instance segmentation for the apple'
    proposal = build_proposal(
        CompactIntent.model_validate({**intent(), 'reference_role': 'none',
            'visual_description': 'A photograph of a red apple on a wooden table, with ' + annotation}),
        'Generate an apple photograph with annotations', [], [], adapters(), {'label_type': label_type},
    )
    assert proposal.task_spec.visual_description == 'A photograph of a red apple on a wooden table'
    assert annotation not in proposal.stages[0].params['prompt']
    assert proposal.task_spec.label_type == label_type


def test_refinement_cleans_legacy_annotation_rendering_without_mutating_plan():
    from copy import deepcopy
    from app.platform.planning.planning_graph import patch_existing_plan

    proposal = build_proposal(
        CompactIntent.model_validate({**intent(), 'reference_role': 'none'}),
        'Generate object images', [], [], adapters(), {'label_type': 'bbox'},
    )
    legacy_scene = 'A photograph of an object, with object detection bounding box for the object visible'
    previous = {
        'task_spec': {**proposal.task_spec.model_dump(mode='json'),
                      'visual_description': legacy_scene},
        'stages': [stage.model_dump(mode='json') for stage in proposal.stages],
        'understanding': {
            'visual_requirements': [r.model_dump(mode='json') for r in proposal.visual_requirements],
            'strategy': proposal.strategy.model_dump(mode='json'),
        },
    }
    previous['stages'][0]['params'].update(prompt=legacy_scene, source_prompt=legacy_scene)
    original = deepcopy(previous)
    result = patch_existing_plan(previous, {'target_count': 3}, adapters())
    assert result.task_spec.visual_description == 'A photograph of an object'
    assert 'bounding box' not in result.stages[0].params['prompt']
    assert result.task_spec.label_type == 'bbox'
    assert previous == original


@pytest.mark.parametrize('label_type', ['bbox', 'mask'])
def test_annotation_type_is_preserved_without_fabricating_geometry(label_type):
    proposal = build_proposal(
        CompactIntent.model_validate({**intent(), 'reference_role': 'none'}),
        'Generate object images with annotations', [], [], adapters(), {'label_type': label_type},
    )
    assert proposal.task_spec.label_type == label_type
    assert proposal.stages[0].adapter_id == 'diffusers_t2i'
    assert not {'boxes', 'masks', 'annotations'} & proposal.stages[0].params.keys()


def test_partial_budget_override_retains_defaults_without_rejecting_plan():
    overrides = {'constraints': {'max_budget_credits': 10}, 'classes': [{'name': 'chair'}]}
    proposal = build_proposal(
        CompactIntent.model_validate({**intent(), 'reference_role': 'none'}),
        'Generate chairs', [], [], adapters(), overrides,
    )
    planner.validate_overrides(proposal, overrides)
    with pytest.raises(ValueError, match='constraints'):
        planner.validate_overrides(proposal, {'constraints': {'max_budget_credits': 11}})
    with pytest.raises(ValueError, match='classes'):
        planner.validate_overrides(proposal, {'classes': [{'name': 'table'}]})


def test_native_ollama_axes_and_no_external_or_execution_metadata(monkeypatch):
    config = settings()
    config.ollama_planning_enabled = True
    config.ollama_model = 'qwen2.5:3b'
    config.ollama_base_url = 'http://local.invalid:11434'
    config.planner_api_key = ''
    output = {
        'operation': 'create', 'content_policy': 'allowed', 'classes': [{'name': 'chair'}],
        'target_count': 5, 'reference_role': 'none',
        'generation_subject': 'chair', 'visual_description': 'A chair',
        'environments': ['office', 'home'], 'camera_angles': ['front', 'side'],
        'lighting': ['daylight', 'warm artificial light'],
    }
    calls = []
    def post(client, url, **kwargs):
        assert url == config.ollama_base_url + '/api/chat'
        calls.append(kwargs['json'])
        return httpx.Response(200, json={'message': {'content': json.dumps(output)}, 'done_reason': 'stop'})
    monkeypatch.setattr(httpx.Client, 'post', post)
    proposal, audit = try_compact(
        httpx.Client(), config,
        'Generate 5 realistic chairs in different environments with varying camera angles and lighting.',
        [], adapters(), {'target_count': 5, 'constraints': {'max_budget_credits': 10}},
    )
    assert len(calls) == 1 and calls[0]['stream'] is False
    assert 'max_budget_credits' not in json.dumps(calls[0])
    assert calls[0]['format']['properties']['environments']['minItems'] == 2
    assert proposal.task_spec.target_count == 5 and audit[0]['provider'] == 'ollama'
    assert 'photorealistic photograph' in proposal.task_spec.required_attributes


@pytest.mark.parametrize('operation,policy,supported,allowed', [
    ('create', 'allowed', True, True), ('unsupported', 'allowed', False, True),
    ('vary', 'prohibited', True, False),
    ('edit', 'allowed', True, True),
])
def test_native_enum_conversion_never_infers_policy(operation, policy, supported, allowed):
    data = {'operation': operation, 'content_policy': policy, 'reference_role': 'none'}
    parsed = parse_intent({'choices': [{'message': {'content': json.dumps(data)}}]})
    assert parsed.supported is supported and parsed.policy_allowed is allowed
    data['policy_allowed'] = True
    with pytest.raises(ValueError, match='Conflicting'):
        parse_intent({'choices': [{'message': {'content': json.dumps(data)}}]})


@pytest.mark.parametrize('repeated,prohibited', [(False, False), (True, False), (False, True)])
def test_reference_contradiction_gets_one_correction_without_external_inference(
    monkeypatch, repeated, prohibited,
):
    config = settings()
    config.ollama_planning_enabled = True
    config.ollama_model = 'qwen2.5:3b'
    config.ollama_base_url = 'http://local.invalid:11434'
    config.external_inference_enabled = False
    config.planner_api_key = ''
    reference = {'id': uuid4()}
    calls = []

    def post(client, url, **kwargs):
        assert url == config.ollama_base_url + '/api/chat'
        body = kwargs['json']
        calls.append(body)
        assert 'none' not in body['format']['properties']['reference_role']['enum']
        output = {
            'operation': 'create', 'content_policy': 'prohibited' if prohibited else 'allowed',
            'classes': [{'name': 'textured fabric'}], 'target_count': 5,
            'generation_subject': 'fabric', 'visual_description': 'Textured fabric',
            'reference_purpose': None if len(calls) == 1 or repeated else 'source_variation',
            'reference_role': 'none' if len(calls) == 1 or repeated else 'source',
            'pixel_conditioning_required': True,
        }
        return httpx.Response(200, json={'message': {'content': json.dumps(output)}})

    monkeypatch.setattr(httpx.Client, 'post', post)
    with httpx.Client() as client:
        if repeated or prohibited:
            with pytest.raises(planner.PlannerError) as error:
                try_compact(client, config, 'Create fabric variations', [reference], adapters(), {})
            assert error.value.code == ('policy_violation' if prohibited else 'planner_invalid_output')
            if repeated:
                assert 'Uploaded references conflict' in str(error.value)
            assert len(calls) == (1 if prohibited else 2)
        else:
            proposal, _ = try_compact(
                client, config, 'Create fabric variations', [reference], adapters(), {},
            )
            assert len(calls) == 2
            assert 'Uploaded references conflict' in calls[1]['messages'][-1]['content']
            assert proposal.stages[0].adapter_id == 'diffusers_img2img'
            assert proposal.stages[0].params['source_asset_id'] == str(reference['id'])
            assert proposal.reference_analysis == []


def test_compact_does_not_accept_identity_request():
    data = {**intent(), 'reference_role': 'identity'}
    assert build_proposal(CompactIntent.model_validate(data), 'Same rack', [{'id': uuid4()}], [], adapters(), {}) is None


def test_compact_body_contains_no_execution_schema_or_pixels():
    body = request_body(settings(), 'Generate racks', [{'id': uuid4()}], {})
    encoded = json.dumps(body)
    assert 'PlannerProposal' not in encoded and 'image_url' not in encoded
    assert len(encoded) < 2500


def test_explicit_realism_and_environment_requirements_cannot_disappear():
    from app.platform.planning.compact import preserve_explicit_requirements
    data={**intent(),'reference_role':'none','classes':[{'name':'office chair'}], 'required_attributes':[]}
    prompt='Generate realistic chairs in different office environments and camera angles'
    with pytest.raises(ValueError,match='environment'):
        preserve_explicit_requirements(CompactIntent.model_validate(data),prompt)
    data['variations']['custom'].append({'name':'environment','values':['bright office','home office']})
    parsed=preserve_explicit_requirements(CompactIntent.model_validate(data),prompt)
    proposal=build_proposal(parsed,prompt,[],[],adapters(),{})
    from app.platform.planning.planning_intelligence import candidate_parameters, compile_generation
    stage=proposal.stages[0]
    requirements=[r.model_dump(mode='json') for r in proposal.visual_requirements]
    params={**stage.params,'visual_requirements':requirements,'variation_axes':{axis.name:axis.values for axis in parsed.variations.custom}}
    first_params=candidate_parameters(params,0)
    second_params=candidate_parameters(params,3)
    first=compile_generation({'adapter_id':stage.adapter_id,'params':first_params},first_params['visual_requirements'],[])
    second=compile_generation({'adapter_id':stage.adapter_id,'params':second_params},second_params['visual_requirements'],[])
    assert 'photorealistic' in first['prompt'] and 'bright office' in first['prompt']
    assert 'home office' in second['prompt'] and first['prompt'] != second['prompt']
