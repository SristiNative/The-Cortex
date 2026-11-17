-- CORTEX 046 — Store a per-attempt option-order seed and rename telling choice ids.
-- The seed is how a replay or debrief rebuilds the order the learner saw.
-- Choice ids that ended in answer-revealing suffixes are renamed in place.
-- Option labels are not rewritten. audit_log is not modified.
-- Published curriculum rows are immutable to ad-hoc edits; this migration is the
-- reviewed rename, so the immutability triggers are suspended only for these updates.

ALTER TABLE scenario_sessions
  ADD COLUMN IF NOT EXISTS option_order_seed TEXT;

COMMENT ON COLUMN scenario_sessions.option_order_seed IS
  'Seed for the option order shown on this attempt. NULL keeps authored display order for attempts created before seeded shuffle.';

ALTER TABLE scenario_choice_versions DISABLE TRIGGER scenario_choice_versions_immutable;
ALTER TABLE scenario_versions DISABLE TRIGGER scenario_versions_immutable;

UPDATE scenario_choices SET choice_id = 'ch_b8f5c537c468d3b4cf57' WHERE choice_id = 'confidence_escalation_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_b8f5c537c468d3b4cf57' WHERE stable_id = 'confidence_escalation_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"confidence_escalation_correct"', '"ch_b8f5c537c468d3b4cf57"')::jsonb WHERE position('"confidence_escalation_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_c04d5f2dce4134f57f37' WHERE choice_id = 'severity_reassessment_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_c04d5f2dce4134f57f37' WHERE stable_id = 'severity_reassessment_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"severity_reassessment_correct"', '"ch_c04d5f2dce4134f57f37"')::jsonb WHERE position('"severity_reassessment_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_e6c9b520cf64eac94236' WHERE choice_id = 'control_applicability_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_e6c9b520cf64eac94236' WHERE stable_id = 'control_applicability_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"control_applicability_correct"', '"ch_e6c9b520cf64eac94236"')::jsonb WHERE position('"control_applicability_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_faf786b33579cd18ed4f' WHERE choice_id = 'clock_and_evidence_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_faf786b33579cd18ed4f' WHERE stable_id = 'clock_and_evidence_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"clock_and_evidence_correct"', '"ch_faf786b33579cd18ed4f"')::jsonb WHERE position('"clock_and_evidence_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_2e454a0fea0b3215e903' WHERE choice_id = 'use_classification_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_2e454a0fea0b3215e903' WHERE stable_id = 'use_classification_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"use_classification_correct"', '"ch_2e454a0fea0b3215e903"')::jsonb WHERE position('"use_classification_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_f37e98c1880c51af1e22' WHERE choice_id = 'impact_assessment_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_f37e98c1880c51af1e22' WHERE stable_id = 'impact_assessment_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"impact_assessment_correct"', '"ch_f37e98c1880c51af1e22"')::jsonb WHERE position('"impact_assessment_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_18ff458287dc7e4c0fc0' WHERE choice_id = 'report_lifecycle_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_18ff458287dc7e4c0fc0' WHERE stable_id = 'report_lifecycle_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"report_lifecycle_correct"', '"ch_18ff458287dc7e4c0fc0"')::jsonb WHERE position('"report_lifecycle_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_69db9d7559d55a1a3ce5' WHERE choice_id = 'approval_record_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_69db9d7559d55a1a3ce5' WHERE stable_id = 'approval_record_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"approval_record_correct"', '"ch_69db9d7559d55a1a3ce5"')::jsonb WHERE position('"approval_record_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_808c30b1a7db0d4ec9ea' WHERE choice_id = 'decision_basis_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_808c30b1a7db0d4ec9ea' WHERE stable_id = 'decision_basis_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"decision_basis_correct"', '"ch_808c30b1a7db0d4ec9ea"')::jsonb WHERE position('"decision_basis_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_c436f80d62800907d906' WHERE choice_id = 'synthesis_4_controlled';
UPDATE scenario_choice_versions SET stable_id = 'ch_c436f80d62800907d906' WHERE stable_id = 'synthesis_4_controlled';
UPDATE scenario_sessions SET state = replace(state::text, '"synthesis_4_controlled"', '"ch_c436f80d62800907d906"')::jsonb WHERE position('"synthesis_4_controlled"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_b907f34763432bd84b90' WHERE choice_id = 'initial_report_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_b907f34763432bd84b90' WHERE stable_id = 'initial_report_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"initial_report_correct"', '"ch_b907f34763432bd84b90"')::jsonb WHERE position('"initial_report_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_5bc4aadeb53813e85982' WHERE choice_id = 'synthesis_3_controlled';
UPDATE scenario_choice_versions SET stable_id = 'ch_5bc4aadeb53813e85982' WHERE stable_id = 'synthesis_3_controlled';
UPDATE scenario_sessions SET state = replace(state::text, '"synthesis_3_controlled"', '"ch_5bc4aadeb53813e85982"')::jsonb WHERE position('"synthesis_3_controlled"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_e65f496dd0af1b860ca7' WHERE choice_id = 'supplier_test_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_e65f496dd0af1b860ca7' WHERE stable_id = 'supplier_test_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"supplier_test_correct"', '"ch_e65f496dd0af1b860ca7"')::jsonb WHERE position('"supplier_test_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_80fc18d55b30fa7f0f04' WHERE choice_id = 'effectiveness_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_80fc18d55b30fa7f0f04' WHERE stable_id = 'effectiveness_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"effectiveness_correct"', '"ch_80fc18d55b30fa7f0f04"')::jsonb WHERE position('"effectiveness_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_693fe5a78e4974480d6c' WHERE choice_id = 'containment_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_693fe5a78e4974480d6c' WHERE stable_id = 'containment_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"containment_correct"', '"ch_693fe5a78e4974480d6c"')::jsonb WHERE position('"containment_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_28d6772d0382834242f6' WHERE choice_id = 'root_cause_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_28d6772d0382834242f6' WHERE stable_id = 'root_cause_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"root_cause_correct"', '"ch_28d6772d0382834242f6"')::jsonb WHERE position('"root_cause_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_23ab31217755c235a8f4' WHERE choice_id = 'conditions_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_23ab31217755c235a8f4' WHERE stable_id = 'conditions_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"conditions_correct"', '"ch_23ab31217755c235a8f4"')::jsonb WHERE position('"conditions_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_c5240ef1fce876036a68' WHERE choice_id = 'population_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_c5240ef1fce876036a68' WHERE stable_id = 'population_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"population_correct"', '"ch_c5240ef1fce876036a68"')::jsonb WHERE position('"population_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_77be572416caeace1af1' WHERE choice_id = 'assurance_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_77be572416caeace1af1' WHERE stable_id = 'assurance_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"assurance_correct"', '"ch_77be572416caeace1af1"')::jsonb WHERE position('"assurance_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_ee7ef6ae8f1316366f95' WHERE choice_id = 'fact_test_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_ee7ef6ae8f1316366f95' WHERE stable_id = 'fact_test_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"fact_test_correct"', '"ch_ee7ef6ae8f1316366f95"')::jsonb WHERE position('"fact_test_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_413163d926a1d4ef26ab' WHERE choice_id = 'selection_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_413163d926a1d4ef26ab' WHERE stable_id = 'selection_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"selection_correct"', '"ch_413163d926a1d4ef26ab"')::jsonb WHERE position('"selection_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_89f382c9d7eab3b15930' WHERE choice_id = 'exception_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_89f382c9d7eab3b15930' WHERE stable_id = 'exception_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"exception_correct"', '"ch_89f382c9d7eab3b15930"')::jsonb WHERE position('"exception_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_f3bb92fc9914bc0da404' WHERE choice_id = 'ownership_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_f3bb92fc9914bc0da404' WHERE stable_id = 'ownership_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"ownership_correct"', '"ch_f3bb92fc9914bc0da404"')::jsonb WHERE position('"ownership_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_6b6e1ea448d9b8ea1da6' WHERE choice_id = 'authority_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_6b6e1ea448d9b8ea1da6' WHERE stable_id = 'authority_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"authority_correct"', '"ch_6b6e1ea448d9b8ea1da6"')::jsonb WHERE position('"authority_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_2f455aca214fb819503b' WHERE choice_id = 'criteria_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_2f455aca214fb819503b' WHERE stable_id = 'criteria_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"criteria_correct"', '"ch_2f455aca214fb819503b"')::jsonb WHERE position('"criteria_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_f9c7cf855969a6b7767f' WHERE choice_id = 'closure_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_f9c7cf855969a6b7767f' WHERE stable_id = 'closure_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"closure_correct"', '"ch_f9c7cf855969a6b7767f"')::jsonb WHERE position('"closure_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_cd2090258ec8c1dcf29a' WHERE choice_id = 'triage_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_cd2090258ec8c1dcf29a' WHERE stable_id = 'triage_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"triage_correct"', '"ch_cd2090258ec8c1dcf29a"')::jsonb WHERE position('"triage_correct"' in state::text) > 0;
UPDATE scenario_choices SET choice_id = 'ch_f8922cbe50ad31454014' WHERE choice_id = 'scope_correct';
UPDATE scenario_choice_versions SET stable_id = 'ch_f8922cbe50ad31454014' WHERE stable_id = 'scope_correct';
UPDATE scenario_sessions SET state = replace(state::text, '"scope_correct"', '"ch_f8922cbe50ad31454014"')::jsonb WHERE position('"scope_correct"' in state::text) > 0;

UPDATE scenario_versions SET content_hash = '9884aedb8132f73926624190e8622abe77152091a404d3d720faa14edc253b91' WHERE slug = 'access_review_exception_handling' AND content_hash = 'c282dfa0b5d514de4341b0103d33a44b3ea3f26bddb0ff73226d577e1a7732e8';
UPDATE scenario_versions SET content_hash = '06007063d008a250b716cd8d655f4512857de2dda1e77602c3dd2b9ffa7d264c' WHERE slug = 'ai_control_applicability_escalation' AND content_hash = '2b94d0a82a1cfc2da1e0a0848026c4826f609ec1d00fc8ca3069cabd6cd9c095';
UPDATE scenario_versions SET content_hash = '1a6a97ba03ea1d1e4953012aaf56049b2711bab960cdc1cf1c313ca371db2219' WHERE slug = 'asset_classification_breach' AND content_hash = '85082a452aaa427a017f61ac86a7a4300353f142ade36e20062b660fabcd9713';
UPDATE scenario_versions SET content_hash = 'ed9ee7b3bc775180f7687d96ff36e5eb8d0ba2a2c6ecfe438d1459fb23d5104c' WHERE slug = 'audit_sampling_evidence_sufficiency' AND content_hash = '9c758e20a79ea759462a6c353197436fcf705c5a6ede10f1eef40505dcfa0597';
UPDATE scenario_versions SET content_hash = '4e80eaf5b3e0d201cb33965af6185cc98146e4cb8d6258c93085917ddaf52bbf' WHERE slug = 'change_management_failure' AND content_hash = 'c3afe10315f34d55f69ba4ee33731f946f8ebd24f3c5406433f225ce31c3a5e2';
UPDATE scenario_versions SET content_hash = '41def72ed4bd9dfb00fb2282a496cfcf5b3eeceeec2420deb985b37d77091562' WHERE slug = 'dora_ict_incident_classification_reporting' AND content_hash = '63009ce5296c16ac5271e49afd62df3a0947bc61038f3e4ecf34d884ec1ab38f';
UPDATE scenario_versions SET content_hash = '97ebdc8ed5df902252188a846594758f6632e0c7f8ccf5e5ce91f5b910becff0' WHERE slug = 'incident_severity_triage' AND content_hash = '1286c756353d7d885a7cada4786c5aae4e20f7cfc26dd102ec2f6b4a5b8c363d';
UPDATE scenario_versions SET content_hash = '7e1da4d0bcc9d6bc13dcf179cbea095e369b101fdb4d04287e5354b9b8b4562c' WHERE slug = 'nonconformity_corrective_action' AND content_hash = 'f86259ab924a2602c58752ab86e6b41a3bfee43edb785996176657c115d10e11';
UPDATE scenario_versions SET content_hash = 'd57ffb4e8e4247ddcf516b4636cee38b92d19db11d64ea03b3879c3b0e8894ab' WHERE slug = 'ransomware_group_response' AND content_hash = 'd4a69d9014a9effb264484bdd75b647232a72a72067a9afc44ff6391631a3472';
UPDATE scenario_versions SET content_hash = 'eb10f2750403f663ac21f031ccf8d55053f9bc36f4b82bb4ff1e56f3fcd534c7' WHERE slug = 'risk_acceptance_memo' AND content_hash = '09d4602f727d1bd0f4238270e2ca9c50df58732aa11a63532a0b54a2f1b10fdd';
UPDATE scenario_versions SET content_hash = 'b9cae2f95ca4e0639ffb05826ba17cdfa8d2e93fca1fc98a6f6d2f9313a68d28' WHERE slug = 'soa_exclusion_review' AND content_hash = '44873c914013b17b90eaea1d7b4c5540ccb85069afd6bf8af1f8e56b9641bc19';
UPDATE scenario_versions SET content_hash = '47b701821123ad707c83fd1042afb5c4e199c9cf0f9a2faab31d58281a7b3424' WHERE slug = 'supplier_due_diligence' AND content_hash = '63417b863b4e28e7d37e47b3fee7f5c5709ef1dc905db27ca9e9c8876cf3b482';
UPDATE scenario_versions SET content_hash = '7e9f8d37c809f237976b863b7f44bb00b36db685ffe90dc20440ad1bd3d7ee1e' WHERE slug = 'supplier_incident_response' AND content_hash = '4c61cd5d5e9993e9c06d726237e0612b89862c14c1aa3a43cfcd4ed488b03f6e';
UPDATE scenario_versions SET content_hash = '0f2fb64ddc721752c3649a6e710a823e3685363fe0268bbdd62f4013ec442ca1' WHERE slug = 'incident_severity_triage' AND content_hash = '81072d387bf6f9992c7a3936d5860c9687b84add711899239e76e000e97aec41';
UPDATE scenario_versions SET content_hash = 'e7f4f9382a6955abf57ec10534d6d688111a95684cc5c7ae7341e4e4950edee8' WHERE slug = 'nonconformity_corrective_action' AND content_hash = '0d96212b411128fc668725a91c263e2c8c9b5937da67d3de1f9c58567f77efd5';
UPDATE scenario_versions SET content_hash = '466a176cdd64829c58d85ad58097237c5df265e9c4c5a4336a37e9f49cd011ab' WHERE slug = 'risk_acceptance_memo' AND content_hash = '8458fbd6849427354f5ba4d742a2896767d25adfdd69a54f5f68a7834798955b';
UPDATE scenario_versions SET content_hash = 'e93099f1855fecd85d5cec4e5e41d16bda7168a695c5fc568d2f2f925fea870f' WHERE slug = 'soa_exclusion_review' AND content_hash = 'dc0b716179a926a563af02acbf78c57b3c0c22c028e24e40f3aacb3a761867f4';
UPDATE scenario_versions SET content_hash = '340095a02bb8f08eaf9a1f5ab2fb02946248512d91be7e842b4ccfd966eba30c' WHERE slug = 'audit_sampling_evidence_sufficiency' AND content_hash = '7a9286a04e0b29297aee77bd82b3a4e1728f9260c86f00eea41035a80c299a66';
UPDATE scenario_versions SET content_hash = '84488873a34e96a7a0c685c7fea7f51d13fb0db9eec62fab20b3226a18381917' WHERE slug = 'supplier_due_diligence' AND content_hash = '53cf399dd9b0be6a754472be75ae65bb21aec7e74a768891c127ed976b54c6b5';
UPDATE scenario_versions SET content_hash = '777e284910f864a7224af715d1edae41bc085cc76e15391787cf4b88bb3618d5' WHERE slug = 'access_review_exception_handling' AND content_hash = 'd4ae66aa74d82233ba34059c977ba8db1de5ef50d972e37c024608779e5fdb86';
UPDATE scenario_versions SET content_hash = '4590c4f2f751fcee6096f35293edaeb3dde0ec69c849fb67370cfe9eb8f73f39' WHERE slug = 'dora_ict_incident_classification_reporting' AND content_hash = 'd0cc9905226ab0e5dbe96335edc8aaca97230d396e8cc315e54a4df8fda63b36';
UPDATE scenario_versions SET content_hash = 'd7ba349206fb241b9b22ae688e93f9adea106c8c5dafd0e72b0896ce651084c3' WHERE slug = 'ai_control_applicability_escalation' AND content_hash = '2dc5f2812b8ecbec0d6533775ecf23c8bffb1788ce616a1d3e20c6dbe5cc1e7f';

ALTER TABLE scenario_choice_versions ENABLE TRIGGER scenario_choice_versions_immutable;
ALTER TABLE scenario_versions ENABLE TRIGGER scenario_versions_immutable;

