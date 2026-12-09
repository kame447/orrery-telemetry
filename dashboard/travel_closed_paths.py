"""Darwin ACL admission shared by the unprivileged client and root helper."""
import ctypes
import errno
import os


# sys/acl.h: write, delete, append, delete-child, attributes, xattrs, ACL, owner.
_WRITE_PERMISSIONS = (1 << 2, 1 << 4, 1 << 5, 1 << 6, 1 << 8, 1 << 10, 1 << 12, 1 << 13)


def safe_acl(path, *, empty=False, observed=None):
    try:
        if observed is None:
            observed = os.lstat(path)

        def unchanged():
            current = os.lstat(path)
            fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid', 'st_nlink', 'st_ctime_ns')
            return all(getattr(current, field) == getattr(observed, field) for field in fields)

        lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
        for name, args, result in (
            ('acl_get_file', (ctypes.c_char_p, ctypes.c_int), ctypes.c_void_p),
            ('acl_valid', (ctypes.c_void_p,), ctypes.c_int),
            ('acl_get_entry', (ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)), ctypes.c_int),
            ('acl_get_tag_type', (ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)), ctypes.c_int),
            ('acl_get_permset', (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)), ctypes.c_int),
            ('acl_get_perm_np', (ctypes.c_void_p, ctypes.c_uint32), ctypes.c_int),
            ('acl_free', (ctypes.c_void_p,), ctypes.c_int),
        ):
            function = getattr(lib, name)
            function.argtypes, function.restype = args, result
        acl = lib.acl_get_file(os.fsencode(path), 0x100)  # ACL_TYPE_EXTENDED
        if not acl:
            # Darwin may report no extended ACL as ENOENT. Distinguish that
            # from an absent/replaced path before accepting the empty ACL.
            return ctypes.get_errno() == errno.ENOENT and unchanged()
        try:
            if lib.acl_valid(acl) != 0:
                return False
            entry, position = ctypes.c_void_p(), 0
            while lib.acl_get_entry(acl, position, ctypes.byref(entry)) == 0:
                position = -1  # ACL_NEXT_ENTRY
                if empty or not entry.value:
                    return False
                tag, permissions = ctypes.c_int(), ctypes.c_void_p()
                if lib.acl_get_tag_type(entry, ctypes.byref(tag)) != 0:
                    return False
                if tag.value == 2:  # ACL_EXTENDED_DENY
                    continue
                if tag.value != 1 or lib.acl_get_permset(entry, ctypes.byref(permissions)) != 0:
                    return False
                if any(lib.acl_get_perm_np(permissions, value) != 0 for value in _WRITE_PERMISSIONS):
                    return False
            return ctypes.get_errno() == errno.EINVAL and unchanged()
        finally:
            lib.acl_free(acl)
    except (OSError, AttributeError):
        return False
