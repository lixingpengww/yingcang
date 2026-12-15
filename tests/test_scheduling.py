import unittest

from scheduling import next_download, next_export, next_start, queue_details


def bt(jid, status):
    return {'id': jid, 'engine': 'qbittorrent', 'status': status}


def cloud(jid, status):
    return {'id': jid, 'engine': 'quark', 'status': status}


class StageQueueTests(unittest.TestCase):
    def test_waiting_for_metadata_does_not_block_another_probe(self):
        jobs = [bt('new', 'queued'), bt('old', 'metadata')]
        self.assertIs(next_start(jobs), jobs[0])

    def test_two_probes_fill_metadata_slots_without_blocking_cloud(self):
        jobs = [bt('third', 'queued'), cloud('cloud', 'queued'), bt('b', 'metadata'), bt('a', 'metadata')]
        self.assertEqual(next_start(jobs)['id'], 'cloud')
        jobs[1]['status'] = 'downloading'
        self.assertIsNone(next_start(jobs))

    def test_pending_preparation_also_reserves_a_metadata_slot(self):
        self.assertIsNone(next_start([bt('c', 'queued'), bt('b', 'preparing'), bt('a', 'metadata')]))

    def test_nas_copy_and_payload_download_do_not_block_probes(self):
        jobs = [bt('new', 'queued'), bt('copy', 'exporting'), bt('payload', 'downloading')]
        self.assertEqual(next_start(jobs)['id'], 'new')

    def test_only_one_payload_can_start(self):
        jobs = [bt('next', 'download_wait'), bt('active', 'downloading')]
        self.assertIsNone(next_download(jobs))
        jobs[1]['status'] = 'exporting'
        self.assertIs(next_download(jobs), jobs[0])

    def test_payload_wait_is_fifo_even_while_metadata_is_stuck(self):
        jobs = [bt('new', 'download_wait'), bt('old', 'download_wait'), bt('stuck', 'metadata')]
        self.assertEqual(next_download(jobs)['id'], 'old')

    def test_nas_export_cannot_overlap_cloud_copy(self):
        jobs = [bt('ready', 'export_wait'), cloud('copy', 'downloading')]
        self.assertIsNone(next_export(jobs))

    def test_cloud_copy_cannot_overlap_bt_export(self):
        jobs = [cloud('ready', 'queued'), bt('copy', 'exporting')]
        self.assertIsNone(next_start(jobs))

    def test_export_and_cloud_queue_share_fifo_nas_slot(self):
        jobs = [cloud('new', 'queued'), bt('old', 'export_wait')]
        self.assertEqual(next_export(jobs)['id'], 'old')
        self.assertIsNone(next_start(jobs))
        jobs.reverse()
        self.assertEqual(next_export(jobs)['id'], 'new')
        self.assertEqual(next_start(jobs)['id'], 'new')

    def test_failed_cancelled_and_completed_jobs_never_restart(self):
        jobs = [bt('a', 'failed'), bt('b', 'cancelled'), cloud('c', 'complete')]
        self.assertIsNone(next_start(jobs))
        self.assertIsNone(next_download(jobs))
        self.assertIsNone(next_export(jobs))

    def test_queue_explanation_accepts_a_diagnostics_snapshot(self):
        jobs = [bt('ready', 'download_wait')]
        self.assertIn('正在检查缓存空间', queue_details(dict(jobs[0]), jobs)['queue_reason'])
        jobs.append(bt('active', 'downloading'))
        self.assertIn('前一项', queue_details(dict(jobs[0]), jobs)['queue_reason'])

    def test_cache_wait_reason_survives_other_stage_updates(self):
        job = bt('ready', 'download_wait')
        job['queue_note'] = '等待释放缓存'
        self.assertEqual(queue_details(job, [job])['queue_reason'], '等待释放缓存')


if __name__ == '__main__':
    unittest.main()
