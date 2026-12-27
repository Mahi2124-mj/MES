#!/usr/bin/env python3
"""
AUTO-GENERATED COLLECTOR — YNC_RC
Line ID    : 28
Table      : ync_recliner_complete
Generated  : 2026-11-21 11:50:15

DO NOT EDIT MANUALLY — regenerate via admin panel if config changes.
"""

# ── Re-use the shared collector engine ───────────────────────
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector_engine import CollectorEngine

CONFIG = {
    "line_id":    28,
    "line_name":  "YNC_RC",
    "table_name": "ync_recliner_complete",
    "plc_ip":     "192.168.32.117",
    "plc_port":   502,
    "ok_bit":     "D6001",
    "ng_bit":     "D6002",
    "status_addr":"D6005",
    "model_addr": "D6048",
    "ideal_ct":   16.0,
    "max_ct":     17.0,
    "models":     {1: 'YJC_SSR_OTR_RH', 2: 'YJC_SSR_OTR_LH', 3: 'YCA_RC_SSR_OTR_RH', 4: 'YCA_RC_SSR_OTR_LH', 7: 'YNC_SSR_OTR_RH', 8: 'YNC_SSR_OTR_LH', 11: 'YHB_SSR_OTR_RH', 12: 'YHB_SSR_OTR_LH', 13: 'YFG_SSR_OTR_RH', 14: 'YFG_SSR_OTR_LH', 15: 'YXA_SSR_OTR_RH', 16: 'YXA_SSR_OTR_LH', 17: 'YTA_SSR_OTR_RH', 18: 'YTA_SSR_OTR_LH', 19: 'YED_SSR_OTR_RH', 20: 'YED_SSR_OTR_LH', 21: 'Y17_SSR_OTR_RH', 22: 'Y17_SSR_OTR_LH'},
    "status_map": {0: {'name': 'IDLE', 'loss': None}, 1: {'name': 'RUNNING', 'loss': None}, 2: {'name': 'BREAKDOWN', 'loss': 'breakdown'}, 3: {'name': 'QUALITY_ISSUE', 'loss': 'quality'}, 4: {'name': 'MODEL_SETUP', 'loss': 'setup'}, 5: {'name': 'MATERIAL_WAIT', 'loss': 'material'}, 6: {'name': 'OTHER_LOSS', 'loss': 'others'}, 7: {'name': 'CHANGE_OVER', 'loss': 'change_over'}, 8: {'name': 'BREAK', 'loss': 'break'}},
    "breaks":     [],
    "shifts":     {'A': {'start': '08:30:00', 'end': '17:15:00', 'plan': 1750, 'crosses_midnight': False}, 'B': {'start': '18:30:00', 'end': '03:15:00', 'plan': 1750, 'crosses_midnight': True}},
}

if __name__ == "__main__":
    engine = CollectorEngine(CONFIG)
    engine.run()
