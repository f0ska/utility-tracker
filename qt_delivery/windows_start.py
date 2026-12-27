"""First step of the packaged Windows program, before Qt is imported.

The installer starts the program with an option of its own after each installation, update and
removal; run() answers it and ends the process. An update that was prepared but not applied stays
so: the program applies one only on the user's command.
"""
import velopack

velopack.App().set_auto_apply_on_startup(False).run()
