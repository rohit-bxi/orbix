# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
import json
from unittest.mock import MagicMock, patch

import requests

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.bxi_assessment_hub.models.ai_client import BxiAiTimeoutError


@tagged('post_install', '-at_install')
# Raising a translated UserError/BxiAiContentError from deep inside a mocked HTTP call (no
# web request/lang in context) makes odoo.tools.translate log a full stack-trace WARNING for
# every expected error below; mute it so the log only shows genuine failures.
# (Muted in setUp: mute_logger on the class turns it into a function, so no test runs.)
class TestAiClient(TransactionCase):

    def setUp(self):
        super().setUp()
        self.enterContext(mute_logger('odoo.tools.translate'))
        icp = self.env['ir.config_parameter'].sudo()
        icp.set_param('bxi_assessment_hub.anthropic_api_key', 'test-key')
        # This DB has a real 'anthropic_model' override configured for actual use of the
        # AI feature; clear it here (the TransactionCase rollback restores it after the
        # test) so tests don't depend on that ambient, environment-specific setting.
        icp.set_param('bxi_assessment_hub.anthropic_model', False)
        self.client = self.env['bxi.ai.client']

    def _mock_response(self, text, status_code=200, finish_reason=None, reasoning=None):
        response = MagicMock()
        response.status_code = status_code
        message = {'content': text}
        if reasoning is not None:
            message['reasoning'] = reasoning
        choice = {'message': message}
        if finish_reason is not None:
            choice['finish_reason'] = finish_reason
        body = json.dumps({'choices': [choice]})
        response.iter_content.return_value = [body.encode('utf-8')]
        return response

    def _timeout_response(self):
        response = MagicMock()
        response.iter_content.side_effect = requests.exceptions.Timeout('exceeded hard deadline')
        return response

    def test_get_config_defaults_model(self):
        config = self.client._get_config()
        self.assertEqual(config['api_key'], 'test-key')
        self.assertEqual(config['model'], 'anthropic/claude-sonnet-5')

    def test_call_raises_when_not_configured(self):
        self.env['ir.config_parameter'].sudo().set_param('bxi_assessment_hub.anthropic_api_key', False)
        with self.assertRaises(UserError):
            self.client._call('prompt')

    def test_extract_json_plain(self):
        self.assertEqual(self.client._extract_json('{"a": 1}'), {'a': 1})

    def test_extract_json_markdown_fenced(self):
        self.assertEqual(self.client._extract_json('```json\n{"a": 1}\n```'), {'a': 1})

    def test_extract_json_takes_the_last_draft_of_a_thinking_reply(self):
        """A model thinking aloud: an HTML sketch, two JSON drafts, then cut
        off before its final answer."""
        text = ('Here\'s a thinking process:\n1. Plan `<h2>` headings.\n```html\n<h2>Draft</h2>\n```\n'
                'First try:\n```json\n{"title": "Old", "summary": "x"}\n```\n'
                'Better:\n```json\n{"title": "New", "summary": "y"}\n```\n'
                'Wait, I used `<sup>` which is not allowed. Let me fix {"title": ')
        self.assertEqual(self.client._extract_json(text), {'title': 'New', 'summary': 'y'})

    def test_extract_json_invalid_raises(self):
        with self.assertRaises(UserError):
            self.client._extract_json('not json')

    def test_extract_json_with_surrounding_commentary(self):
        text = 'Sure, here are the questions:\n[{"a": 1}]\nLet me know if you need more!'
        self.assertEqual(self.client._extract_json(text), [{'a': 1}])

    def test_extract_json_keeps_latex_maths(self):
        """LaTeX in a JSON string is not valid JSON (seen on the server: a
        question paper lost to one \\( ); it is read with its backslashes."""
        text = r'[{"question_text": "Solve the quadratic equation \(2x^{2}-8x+6=0\) by factorising.", ' \
               r'"answer": "\frac{8 \pm \sqrt{16}}{4}, \beta, \underline{x = 1}"}]'
        self.assertEqual(self.client._extract_json(text), [{
            'question_text': 'Solve the quadratic equation \\(2x^{2}-8x+6=0\\) by factorising.',
            'answer': '\\frac{8 \\pm \\sqrt{16}}{4}, \\beta, \\underline{x = 1}'}])
        # Real escapes are untouched.
        text = r'{"a": "line 1\nline 2\t\"q\" C:\\dir caf\u00e9"}'
        self.assertEqual(self.client._extract_json(text), {'a': 'line 1\nline 2\t"q" C:\\dir caf\u00e9'})

    def test_extract_json_reads_common_slips(self):
        """The usual slips of weaker models (the server log showed a question
        list the parser gave up on). A raw line break or tab inside a string
        is read; it used to return the inner options list instead. Trailing
        commas and Python's True / False / None are mended, only outside
        strings."""
        text = '[{"question_text": "Solve x^2 - 5x + 6 = 0.\nShow\tsteps.", ' \
               '"options": [{"option_text": "2, 3", "is_correct": true}]}]'
        self.assertIn('\n', text)
        self.assertEqual(self.client._extract_json(text), [{
            'question_text': 'Solve x^2 - 5x + 6 = 0.\nShow\tsteps.',
            'options': [{'option_text': '2, 3', 'is_correct': True}]}])
        text = 'Here you go:\n[{"question_text": "Is None, True, or False, ]valid?", "options": [' \
               '{"option_text": "True", "is_correct": True}, {"option_text": "x", "is_correct": False,},], ' \
               '"note": None,},]'
        with self.assertLogs('odoo.addons.bxi_assessment_hub.models.ai_client', 'WARNING'):
            value = self.client._extract_json(text)
        self.assertEqual(value, [{
            'question_text': 'Is None, True, or False, ]valid?',
            'options': [{'option_text': 'True', 'is_correct': True}, {'option_text': 'x', 'is_correct': False}],
            'note': None}])

    def test_extract_json_object_with_a_list_inside_and_commentary(self):
        """A wrapped object is read whole, not as the list inside it (seen
        on the server: notes came back as their key_points list)."""
        text = 'Here are the notes:\n{"title": "Quadratics", "key_points": ["Standard form", "Formula"], ' \
               '"content_html": "<p>ax^2 + bx + c = 0</p>"}\nHope this helps.'
        self.assertEqual(self.client._extract_json(text), {
            'title': 'Quadratics', 'key_points': ['Standard form', 'Formula'],
            'content_html': '<p>ax^2 + bx + c = 0</p>'})
        # An array of objects with commentary still comes back as the array.
        text = 'Questions:\n[{"q": "1", "options": ["a", "b"]}, {"q": "2"}]\nDone.'
        self.assertEqual(self.client._extract_json(text), [{'q': '1', 'options': ['a', 'b']}, {'q': '2'}])

    def test_extract_json_salvages_truncated_array(self):
        text = '[{"a": 1}, {"b": 2}, {"c": "unterminated str'
        self.assertEqual(self.client._extract_json(text), [{'a': 1}, {'b': 2}])

    def test_extract_json_no_salvage_when_no_complete_item(self):
        with self.assertRaises(UserError):
            self.client._extract_json('[{"a": "unterminated str')

    def test_extract_json_salvages_truncated_object(self):
        text = '{"awarded_marks": 4, "rationale": "Good answer because it covers the key'
        self.assertEqual(
            self.client._extract_json(text),
            {'awarded_marks': 4, 'rationale': 'Good answer because it covers the key'})

    def test_extract_json_no_salvage_when_object_has_no_fields(self):
        with self.assertRaises(UserError):
            self.client._extract_json('{"awarded_ma')

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_call_network_error_raises_user_error(self, mock_post):
        mock_post.side_effect = requests.RequestException('boom')
        with self.assertRaises(UserError):
            self.client._call('prompt')

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.time.monotonic')
    def test_read_with_hard_deadline_raises_timeout_when_exceeded(self, mock_monotonic):
        # Exercise the deadline-checking loop directly rather than through
        # the full _call()/_get_config() path: _get_config() reads config
        # parameters via Odoo's ormcache, which also calls time.monotonic()
        # internally, so patching it globally around the full call would
        # non-deterministically consume side-effect values meant for this
        # test and make the test itself flaky, not the code under test.
        response = MagicMock()
        response.iter_content.return_value = [b'chunk-one', b'chunk-two']
        mock_monotonic.side_effect = [0, 1000]
        with self.assertRaises(requests.exceptions.Timeout):
            self.client._read_with_hard_deadline(response, 90)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_call_wraps_hard_deadline_timeout_as_timeout_error(self, mock_post):
        # Specifically BxiAiTimeoutError (a BxiAiContentError), not a plain
        # UserError: callers need to distinguish "too slow, shrink/retry"
        # from "broken connection, give up" failures.
        response = MagicMock()
        response.iter_content.side_effect = requests.exceptions.Timeout('exceeded hard deadline')
        mock_post.return_value = response
        with self.assertRaises(BxiAiTimeoutError):
            self.client._call('prompt')

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_generate_questions_success(self, mock_post):
        payload = [
            {'question_type': 'short_answer', 'question_text': 'Define X', 'marks': 2,
             'sample_answer_keywords': 'x definition'},
            {'question_type': 'mcq', 'question_text': 'Pick one', 'marks': 1, 'options': [
                {'option_text': 'A', 'is_correct': True},
                {'option_text': 'B', 'is_correct': False},
            ]},
        ]
        mock_post.return_value = self._mock_response(json.dumps(payload))
        rows = self.client.generate_questions('Class 10', 'Physics', 'Motion', 'medium', 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]['question_type'], 'mcq')
        self.assertEqual(len(rows[1]['options']), 2)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_generate_questions_drops_invalid_mcq(self, mock_post):
        payload = [
            {'question_type': 'mcq', 'question_text': 'Bad mcq', 'marks': 1, 'options': [
                {'option_text': 'Only one', 'is_correct': True},
            ]},
        ]
        mock_post.return_value = self._mock_response(json.dumps(payload))
        with self.assertRaises(UserError):
            self.client.generate_questions('Class 10', 'Physics', 'Motion', 'medium', 1)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_generate_questions_http_error_raises(self, mock_post):
        mock_post.return_value = self._mock_response('', status_code=500)
        with self.assertRaises(UserError):
            self.client.generate_questions('Class 10', 'Physics', 'Motion', 'medium', 1)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_call_raises_on_null_content(self, mock_post):
        mock_post.return_value = self._mock_response(None)
        with self.assertRaises(UserError):
            self.client._call('prompt')

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_call_falls_back_to_reasoning_field(self, mock_post):
        mock_post.return_value = self._mock_response(None, reasoning='{"a": 1}')
        self.assertEqual(self.client._call('prompt'), {'a': 1})

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_rate_limit_gives_a_plain_message(self, mock_post):
        response = self._mock_response(None, status_code=429)
        body = json.dumps({'error': {'code': 429, 'message': 'Rate limit exceeded: free-models-per-day. Add 10 credits'}})
        response.iter_content.return_value = [body.encode('utf-8')]
        mock_post.return_value = response
        with self.assertRaisesRegex(UserError, 'usage limit') as caught:
            self.client._call('prompt')
        self.assertNotIn('credits', str(caught.exception))

    def test_extract_json_takes_the_last_unfenced_draft_of_a_thinking_reply(self):
        text = ('We need a JSON object with "title" and "summary". Draft:\n\n'
                '{"title": "Draft 1", "summary": "First try", "key_points": ["a"]}\n\n'
                'Better, with [1, 2] examples. Thus final JSON:\n\n'
                '{"title": "Draft 2", "summary": "Second try", "key_points": ["a", "b"]}\n\n'
                'Check quotes: the content_html "<h2>Quad')
        self.assertEqual(self.client._extract_json(text)['title'], 'Draft 2')
        with self.assertRaises(UserError):
            self.client._extract_json('Thinking about {"title": only one key} and {} - cut off')

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_request_marks_a_reply_taken_from_the_reasoning(self, mock_post):
        mock_post.return_value = self._mock_response(None, reasoning='We need to answer...', finish_reason='length')
        text, choice = self.client._request([{'role': 'user', 'content': 'hi'}])
        self.assertEqual((text, choice.get('from_reasoning')), ('We need to answer...', True))
        mock_post.return_value = self._mock_response('Hello', reasoning='thinking')
        text, choice = self.client._request([{'role': 'user', 'content': 'hi'}])
        self.assertEqual((text, choice.get('from_reasoning')), ('Hello', None))

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_call_raises_clear_error_when_truncated(self, mock_post):
        truncated = '[{"question_type": "mcq", "question_text": "Wh'
        mock_post.return_value = self._mock_response(truncated, finish_reason='length')
        with self.assertRaisesRegex(UserError, 'cut off'):
            self.client._call('prompt')

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_generate_questions_scales_max_tokens_with_count(self, mock_post):
        mock_post.return_value = self._mock_response(json.dumps([
            {'question_type': 'short_answer', 'question_text': 'Q', 'marks': 1, 'sample_answer_keywords': 'k'},
        ]))
        self.client.generate_questions('Class 10', 'Physics', 'Motion', 'medium', 3)
        sent_json = mock_post.call_args.kwargs['json']
        self.assertEqual(sent_json['max_tokens'], 300 * 3 + 800)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_generate_questions_chunks_large_requests(self, mock_post):
        # More than MAX_QUESTIONS_PER_REQUEST (5): should be split into a
        # batch of 5 then a batch of 3, each sized/token-budgeted on its own.
        item = {'question_type': 'short_answer', 'question_text': 'Q', 'marks': 1, 'sample_answer_keywords': 'k'}
        mock_post.side_effect = [
            self._mock_response(json.dumps([item])),
            self._mock_response(json.dumps([item])),
        ]
        rows = self.client.generate_questions('Class 10', 'Physics', 'Motion', 'medium', 8)
        self.assertEqual(len(rows), 2)
        self.assertEqual(mock_post.call_count, 2)
        first_max_tokens = mock_post.call_args_list[0].kwargs['json']['max_tokens']
        second_max_tokens = mock_post.call_args_list[1].kwargs['json']['max_tokens']
        self.assertEqual(first_max_tokens, 300 * 5 + 800)
        self.assertEqual(second_max_tokens, 300 * 3 + 800)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_generate_questions_retries_before_shrinking(self, mock_post):
        # AI output is stochastic: a single content error at a given batch
        # size should trigger a plain retry at the SAME size first, not an
        # immediate shrink.
        truncated = '[{"question_type": "mcq", "question_text": "Wh'
        item = {'question_type': 'short_answer', 'question_text': 'Q', 'marks': 1, 'sample_answer_keywords': 'k'}

        mock_post.side_effect = [
            self._mock_response(truncated, finish_reason='length'),
            self._mock_response(json.dumps([item, item])),
        ]
        rows = self.client.generate_questions('Class 10', 'Physics', 'Motion', 'medium', 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(mock_post.call_count, 2)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_generate_questions_shrinks_batch_after_repeated_content_errors(self, mock_post):
        # Once a batch size has exhausted its retries (MAX_ATTEMPTS_PER_BATCH_SIZE),
        # it should shrink to a smaller batch rather than giving up outright.
        truncated = '[{"question_type": "mcq", "question_text": "Wh'
        item = {'question_type': 'short_answer', 'question_text': 'Q', 'marks': 1, 'sample_answer_keywords': 'k'}

        mock_post.side_effect = [
            self._mock_response(truncated, finish_reason='length'),  # batch=2, attempt 1
            self._mock_response(truncated, finish_reason='length'),  # batch=2, attempt 2 -> shrink to 1
            self._mock_response(json.dumps([item])),                 # batch=1
            self._mock_response(json.dumps([item])),                 # batch=1
        ]
        rows = self.client.generate_questions('Class 10', 'Physics', 'Motion', 'medium', 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(mock_post.call_count, 4)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_generate_questions_shrinks_immediately_on_timeout(self, mock_post):
        # Unlike other content errors, a timeout should skip the same-size
        # retry and shrink right away (retrying unchanged would just burn
        # another full timeout for the same result).
        item = {'question_type': 'short_answer', 'question_text': 'Q', 'marks': 1, 'sample_answer_keywords': 'k'}
        mock_post.side_effect = [
            self._timeout_response(),                  # batch=2, times out -> shrink immediately
            self._mock_response(json.dumps([item])),   # batch=1
            self._mock_response(json.dumps([item])),   # batch=1
        ]
        rows = self.client.generate_questions('Class 10', 'Physics', 'Motion', 'medium', 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(mock_post.call_count, 3)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_grade_answer_success(self, mock_post):
        mock_post.return_value = self._mock_response(json.dumps({'awarded_marks': 4, 'rationale': 'Good answer'}))
        result = self.client.grade_answer('What is X?', 'x definition', 'X is ...', 5, 'medium')
        self.assertEqual(result['awarded_marks'], 4)
        self.assertEqual(result['rationale'], 'Good answer')

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_grade_answer_recovers_from_truncated_rationale(self, mock_post):
        # The grading response got cut off mid-rationale (e.g. a reasoning
        # model burning its budget before finishing); the awarded_marks
        # field completed first, so it should still be usable via salvage
        # instead of raising the generic "cut off" error.
        truncated = '{"awarded_marks": 4, "rationale": "Good answer because it explains the'
        mock_post.return_value = self._mock_response(truncated, finish_reason='length')
        result = self.client.grade_answer('What is X?', 'x definition', 'X is ...', 5, 'medium')
        self.assertEqual(result['awarded_marks'], 4)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_grade_answer_clamps_to_max_marks(self, mock_post):
        mock_post.return_value = self._mock_response(json.dumps({'awarded_marks': 999, 'rationale': ''}))
        result = self.client.grade_answer('Q', 'ref', 'answer', 5, 'medium')
        self.assertEqual(result['awarded_marks'], 5)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_grade_answer_retries_on_content_error_then_succeeds(self, mock_post):
        # The model sometimes leaks non-JSON commentary (e.g. safety-check
        # or reasoning text) instead of the requested JSON; a plain retry
        # should recover rather than failing the grading outright.
        mock_post.side_effect = [
            self._mock_response('User Safety: safe'),
            self._mock_response(json.dumps({'awarded_marks': 3, 'rationale': 'ok'})),
        ]
        result = self.client.grade_answer('Q', 'ref', 'answer', 5, 'medium')
        self.assertEqual(result['awarded_marks'], 3)
        self.assertEqual(mock_post.call_count, 2)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_grade_answer_raises_after_exhausting_retries(self, mock_post):
        mock_post.return_value = self._mock_response('User Safety: safe')
        with self.assertRaises(UserError):
            self.client.grade_answer('Q', 'ref', 'answer', 5, 'medium')
        self.assertEqual(mock_post.call_count, 2)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_grade_answer_raises_immediately_on_timeout(self, mock_post):
        # No smaller batch to fall back to for grading, so a timeout should
        # not be retried at all (it would just time out again identically).
        mock_post.return_value = self._timeout_response()
        with self.assertRaises(BxiAiTimeoutError):
            self.client.grade_answer('Q', 'ref', 'answer', 5, 'medium')
        self.assertEqual(mock_post.call_count, 1)

    # -- the request time limit ---------------------------------------------------

    def _in_request_started(self, seconds_ago):
        """Pretend the current thread is an HTTP request that started
        `seconds_ago`, with Odoo's default 120 s real-time limit."""
        import threading
        import time
        thread = threading.current_thread()
        old = getattr(thread, 'start_time', None)
        thread.start_time = time.time() - seconds_ago
        self.addCleanup(setattr, thread, 'start_time', old)
        config = patch('odoo.addons.bxi_assessment_hub.models.ai_client.odoo_config',
                       {'limit_time_real': 120, 'limit_time_real_cron': -1})
        config.start()
        self.addCleanup(config.stop)

    def test_call_timeouts_without_a_request(self):
        self.assertEqual(self.client._call_timeouts(), (30, 90))

    def test_call_timeouts_fit_the_request_time_left(self):
        self._in_request_started(60)
        read_timeout, hard_deadline = self.client._call_timeouts()
        # 120 - 60 - 5 s margin = 55 s left: the read wait and the call fit in it.
        self.assertLessEqual(read_timeout + hard_deadline, 55.1)
        self.assertGreater(hard_deadline, 30)

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_no_call_when_the_request_is_almost_out_of_time(self, mock_post):
        self._in_request_started(110)
        with self.assertRaises(BxiAiTimeoutError):
            self.client._request([{'role': 'user', 'content': 'hi'}])
        mock_post.assert_not_called()

    @patch('odoo.addons.bxi_assessment_hub.models.ai_client.requests.post')
    def test_request_uses_the_shorter_read_timeout(self, mock_post):
        self._in_request_started(90)
        mock_post.return_value = self._mock_response('hello')
        text, _choice = self.client._request([{'role': 'user', 'content': 'hi'}])
        self.assertEqual(text, 'hello')
        read_timeout = mock_post.call_args.kwargs['timeout'][1]
        self.assertLessEqual(read_timeout, 25 / 3 + 0.1)
