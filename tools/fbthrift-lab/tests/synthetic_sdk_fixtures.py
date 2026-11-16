"""Small invented SDK inputs for software tests, never hardware measurements.

These values describe the input contract explicitly; they are not imported from
terminal captures and do not grow automatically with the production parser's
required-option list. Each call returns independent, mutable test data.
"""


def capability_probes():
    advertised_options = (
        'dev', 'eid_idx', 'trans_mode', 'ctp', 'size', 'iters', 'duration',
        'jettys', 'jfs_depth', 'jfr_depth', 'jfc_depth', 'jfs_post_list',
        'jfr_post_list', 'cq_mod', 'inline_size', 'no_peak', 'order_type',
        'port', 'server',
    )
    attributes = {
        'max_jfs_sge': '16', 'max_jfs_rsge': '16', 'max_jfr_sge': '1',
        'max_msg_size': '4194304', 'max_read_size': '4194304',
        'max_write_size': '4194304', 'max_jfs_depth': '0x80',
        'max_jfr_depth': '1024', 'max_jfc_depth': '4096',
        'max_jfs_inline_size': '256',
    }
    return [{
        'event': 'urma_baseline_capability_probe',
        'fixture_scope': 'synthetic input; no executable or device observed',
        'hostname': 'synthetic-' + role,
        'kernel': 'synthetic-kernel',
        'binary': {'status': 'available', 'executable': True,
                   'path': '/synthetic/bin/urma_perftest', 'sha256': 'b' * 64},
        'binary_unchanged_after_commands': True,
        'help': {
            'status': 'complete', 'returncode': 255,
            'recognized_complete_help': True,
            'options': {**{key: 'advertised' for key in advertised_options},
                        'bond_mode': 'not_advertised',
                        'bond_level': 'not_advertised', 'bw_unit': 'not_advertised'},
            'commands': {key: 'advertised' for key in
                         ('send_lat', 'send_bw', 'read_lat', 'read_bw',
                          'write_lat', 'write_bw')},
        },
        'version': {'status': 'complete', 'returncode': 255,
                    'text': "urma_perftest: unrecognized option '--version'\n"},
        'readout_summary': {'version_identity': 'unknown'},
        'device_inventory': {
            'requested_device': 'synthetic_dev_0',
            'devices': [{
                'name': 'synthetic_dev_0', 'eid_index': 0,
                'eid': {'status': 'available', 'value': '2001:db8::' + str(index)},
                'attributes': {key: {'status': 'available', 'value': value}
                               for key, value in attributes.items()},
            }],
        },
    } for index, role in enumerate(('server', 'client'), 1)]


def send_bw_stdout(repeat=0):
    """Tool-shaped text with arbitrary numbers for byte/hash/format tests."""
    return (
        '# Synthetic parser fixture; not a performance result\n'
        'JFS depth           : 64\n'
        'CQ Moderation       : 16\n'
        ' bytes iterations BW peak[MB/sec] BW average[MB/sec] MsgRate[Mpps]\n'
        f'64 10000 0 {100 + repeat}.5 1.0\n'
    )
