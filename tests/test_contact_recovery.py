"""Confirm exact native contact identity before recovery, and preserve cancellation and drafts."""
import base64
import unittest
from unittest.mock import patch
from PySide6.QtWidgets import QMessageBox
import test_gui_chaos as fixture

AUTHOR = base64.b64encode(bytes(range(32))).decode()
OTHER = base64.b64encode(bytes(range(1,33))).decode()


class ContactRecoveryTests(unittest.TestCase):
    """Use real window/dialog controls with a non-mutating native request boundary."""
    setUp=fixture.GuiChaosTests.setUp
    tearDown=fixture.GuiChaosTests.tearDown
    pump=fixture.GuiChaosTests.pump
    setUpClass=classmethod(fixture.GuiChaosTests.setUpClass.__func__)

    def recover(self, approve):
        """Resolve two equal-name contacts and record only an explicitly confirmed deletion."""
        window=self.window
        rows=[dict(key=AUTHOR,contactId=10,name='Same name'),dict(key=OTHER,contactId=11,name='Same name')]
        calls=[]
        completed=[]
        clicked=[]

        def request(command,*args,done=None):
            """Preserve the actual callback seam without touching a native account."""
            calls.append((command,args))
            if command=='request' and args[:2]==('GET','bridge/contacts'):
                done(rows,'')
            elif command=='delete_contact':
                done(dict(deleted=True),'')
            return 1

        def choose(box):
            """Exercise the actual confirmation's destructive and cancel buttons."""
            self.assertIn(AUTHOR,box.text())
            self.assertEqual(box.textFormat().name,'PlainText')
            clicked.append(next(button for button in box.buttons()
                if (box.buttonRole(button)==QMessageBox.ButtonRole.DestructiveRole)==approve))
            return 0

        with patch.object(window,'call',side_effect=request), patch.object(QMessageBox,'exec',new=choose), \
                patch.object(QMessageBox,'clickedButton',new=lambda box:clicked[-1]):
            window.replace_existing_contact(AUTHOR,lambda *value:completed.append(value))
        return calls,completed

    def test_cancel_never_deletes_a_contact(self):
        """Cancellation preserves all contacts and never starts a replacement request."""
        calls,completed=self.recover(False)
        self.assertEqual(completed,[(False,'cancelled')])
        self.assertFalse(any(command=='delete_contact' for command,args in calls))

    def test_remove_targets_the_exact_author_even_when_names_match(self):
        """The matching public author ID, not an alias or list position, binds deletion."""
        calls,completed=self.recover(True)
        deletes=[args[0] for command,args in calls if command=='delete_contact']
        self.assertEqual(deletes,[dict(key=AUTHOR,contactId=10,name='Same name')])
        self.assertEqual(completed,[(True,'')])

    def test_unknown_or_stale_author_cannot_remove_another_contact(self):
        """A disappeared author must not be substituted with a same-name contact."""
        completed=[]

        def request(command,*args,done=None):
            """Return a refreshed list in which the requested author is gone."""
            self.assertNotEqual(command,'delete_contact')
            done([dict(key=OTHER,contactId=10,name='Same name')],'')
            return 1

        with patch.object(self.window,'call',side_effect=request),patch.object(QMessageBox,'exec') as confirm:
            self.window.replace_existing_contact(AUTHOR,lambda *value:completed.append(value))
            confirm.assert_not_called()
        self.assertEqual(completed,[(False,'contact_unavailable')])
