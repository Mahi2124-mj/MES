#!/usr/bin/env python3
"""
AUTO-GENERATED COLLECTOR — YHB_RC
Line ID    : 27
Table      : yhb_recliner_complete
Generated  : 2026-11-21 13:48:21

DO NOT EDIT MANUALLY — regenerate via admin panel if config changes.
"""

# ── Re-use the shared collector engine ───────────────────────
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector_engine import CollectorEngine

CONFIG = {
    "line_id":    27,
    "line_name":  "YHB_RC",
    "table_name": "yhb_recliner_complete",
    "plc_ip":     "192.168.32.77",
    "plc_port":   502,
    "ok_bit":     "D6001",
    "ng_bit":     "D6002",
    "status_addr":"D6005",
    "model_addr": "D200",
    "ideal_ct":   15.94,
    "max_ct":     17.0,
    "models":     {3: 'YCA_RC_SSR_OTR_RH', 4: 'YCA_RC_SSR_OTR_LH', 5: 'YNC_SSR_OTR_RH', 6: 'YNC_SSR_OTR_LH', 7: 'YHB_SSR_OTR_RH', 8: 'YHB_SSR_OTR_LH', 9: 'YFG_SSR_OTR_RH', 10: 'YFG_SSR_OTR_LH', 11: 'YXA_SSR_OTR_RH', 12: 'YXA_SSR_OTR_LH', 13: 'YTA_SSR_OTR_RH', 14: 'YTA_SSR_OTR_LH', 15: 'YED_SSR_OTR_RH', 16: 'YED_SSR_OTR_LH', 17: 'Y17_SSR_OTR_RH', 18: 'Y17_SSR_OTR_LH'},
    "status_map": {0: {'name': 'IDLE', 'loss': None}, 1: {'name': 'RUNNING', 'loss': None}, 2: {'name': 'BREAKDOWN', 'loss': 'breakdown'}, 3: {'name': 'QUALITY_ISSUE', 'loss': 'quality'}, 4: {'name': 'MODEL_SETUP', 'loss': 'setup'}, 5: {'name': 'MATERIAL_WAIT', 'loss': 'material'}, 6: {'name': 'OTHER_LOSS', 'loss': 'others'}, 7: {'name': 'CHANGE_OVER', 'loss': 'change_over'}, 8: {'name': 'BREAK', 'loss': 'break'}},
    "breaks":     [{'start': '01:00:00', 'end': '01:10:00', 'name': 'Night Tea Break'}, {'start': '04:00:00', 'end': '04:10:00', 'name': 'Early Morning Break'}, {'start': '10:00:00', 'end': '10:10:00', 'name': 'Morning Tea Break'}, {'start': '12:00:00', 'end': '12:35:00', 'name': 'Lunch Break'}, {'start': '14:30:00', 'end': '14:40:00', 'name': 'Evening Tea Break'}, {'start': '18:00:00', 'end': '18:10:00', 'name': 'Dinner Break 1'}, {'start': '20:00:00', 'end': '20:10:00', 'name': 'Tea Break'}, {'start': '22:00:00', 'end': '22:35:00', 'name': 'Dinner Break 2'}],
    "shifts":     {'A': {'start': '08:30:00', 'end': '17:15:00', 'plan': 1750, 'crosses_midnight': False}, 'B': {'start': '18:30:00', 'end': '03:15:00', 'plan': 1750, 'crosses_midnight': True}},
}

if __name__ == "__main__":
    engine = CollectorEngine(CONFIG)
    engine.run()
