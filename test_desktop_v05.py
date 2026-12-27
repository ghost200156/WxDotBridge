"""Isolated desktop/model/schema tests; no credentials, network or user state."""
import sqlite3
import unittest
from unittest.mock import Mock
from desktop_state import recent_rows,fragment_progress,fragment_summary
from task_metrics import read_recent
from desktop import Desktop
import tkinter as tk
from desktop_state import demo_snapshot

RID="a"*32
class SplitMetrics(unittest.TestCase):
    def test_old_and_new_schema(self):
        c=sqlite3.connect(":memory:")
        try:
            c.execute("CREATE TABLE jobs(rid TEXT, created INTEGER, phase TEXT)")
            c.execute("INSERT INTO jobs VALUES(?,?,?)",(RID,12345,"wx_unknown"))
            old=read_recent(c,"attention")[0]
            self.assertNotIn("fragment_count",old)
            self.assertEqual(fragment_progress(recent_rows([old])[0]),"—")
            c.execute("ALTER TABLE jobs ADD COLUMN fragment_count INTEGER")
            c.execute("ALTER TABLE jobs ADD COLUMN fragment_next INTEGER")
            c.execute("UPDATE jobs SET fragment_count=3,fragment_next=1")
            row=recent_rows(read_recent(c,"attention"))[0]
            self.assertEqual(fragment_progress(row),"1/3 未确")
            self.assertIn("不自动补发",fragment_summary(row))
            c.execute("UPDATE jobs SET fragment_count=3,fragment_next=3,phase='done'")
            row=recent_rows(read_recent(c,"submitted"))[0]
            self.assertEqual(fragment_progress(row),"3/3")
            self.assertIn("不代表手机实收",fragment_summary(row))
            c.execute("UPDATE jobs SET fragment_next=7")
            self.assertEqual(fragment_progress(recent_rows(read_recent(c))[0]),"—")
        finally:c.close()
    def test_privacy_and_invalid_data(self):
        row=recent_rows([{"rid":RID,"phase":"wx_sending","created_ms":123,"fragment_count":4,"fragment_next":2,"body":"PRIVATE"}])[0]
        self.assertEqual(fragment_progress(row),"2/4")
        self.assertNotIn("PRIVATE",str(row))
        for a,b in [(0,0),(True,0),(9,1),(2,3),("SECRET",1)]:
            self.assertEqual(fragment_progress(dict(fragment_count=a,fragment_next=b)),"—")

class Native(unittest.TestCase):
    def test_split_ui_and_modal_guard(self):
        root=tk.Tk();root.withdraw()
        app=Desktop(root,demo_snapshot,Mock(),smoke=True,recent_fn=lambda **kw:[dict(rid=RID,phase="wx_unknown",created_ms=123,fragment_count=3,fragment_next=1)])
        try:
            app.switch("tasks");root.update_idletasks()
            t=app.recent_tree;t.selection_set(RID);app.update_cancel_button()
            self.assertIn("1/3",t.item(RID,"values")[3])
            self.assertIn("不自动补发",app.value("selected_fragment").get())
            self.assertFalse(app.cancel_selected_job())
            modal=tk.Toplevel(root);modal.withdraw();app.modal_prompt=modal
            app.close_request();self.assertFalse(app.closed)
            app.minimize();self.assertFalse(app.closed)
            app.dismiss_modal();self.assertIsNone(app.modal_prompt)
        finally:app.destroy()
