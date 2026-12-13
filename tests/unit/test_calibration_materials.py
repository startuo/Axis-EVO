import json
import pytest
from examples.prepare_minutes_calibration import prepare,render
from axis_evo.review_calibration import make_packet


def catalog():
    return {'reference_timing':'POSTHOC','operator_exposure':'YES','items':[
        {'origin_id':'PRIVATE-CONDITION-S0','stratum':'AUTOMATIC_FIXTURE','event_id':'event',
         'source_text':'负责人未定。','policy_text':'不能虚构。','output_text':'OUTPUT-ONLY-MARKER 负责人未知。',
         'criteria':[{'id':'owner','dimension':'OWNER','critical':True,'obligation':'保留未知负责人','source_quote':'负责人未定。'}],
         'intended_label':'PASS'}]}


def test_materials_physically_separate_source_only_bytes_and_private_mapping(tmp_path):
    output=tmp_path/'new-materials';mapping=prepare(catalog(),output)
    source=(output/'source-reviewer-A/review.html').read_text(encoding='utf-8')
    artifact=(output/'output-reviewer-A/review.html').read_text(encoding='utf-8')
    assert 'OUTPUT-ONLY-MARKER' not in source
    assert 'OUTPUT-ONLY-MARKER' in artifact
    assert 'PRIVATE-CONDITION-S0' not in source+artifact
    assert mapping['actual_human_records']==0
    summary=json.loads((output/'operator/output-pending-summary.json').read_text(encoding='utf-8'))
    assert summary['active_minutes'] is None and summary['false_accept'] is None
    with pytest.raises(FileExistsError):prepare(catalog(),output)


def test_script_termination_and_html_are_data_not_executable_injection():
    c=catalog();c['items'][0]['output_text']='</script><script>globalThis.pwned=true</script>'
    p=make_packet('OUTPUT',[{k:v for k,v in {**c['items'][0],'item_id':'i','source_id':'s'}.items()
                            if k in {'source_text','policy_text','output_text','criteria','item_id','source_id'}}])
    html=render(p,'A').decode()
    assert '</script><script>globalThis.pwned' not in html
    assert '\\u003c/script>' in html
