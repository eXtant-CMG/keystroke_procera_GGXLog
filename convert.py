import pandas as pd
import re
from xml.sax.saxutils import escape
import io

def convert_keystrokes_to_tei(tsv_bytes, author, title, session, version, output_filename):
    content = tsv_bytes.decode('utf-8', errors='replace')
    
    df = pd.read_csv(io.StringIO(content), sep='\t', skiprows=3)
    first_row = pd.read_csv(io.StringIO(content), sep='\t', nrows=1).to_string()

    keyboard_df = df[df['Device'] == '<KEYBOARD>'].copy()
    keyboard_df.sort_values(by='Start_time', inplace=True)
    keyboard_df['Start_clock'] = (
        keyboard_df['Start_clock']
        .astype(str)
        .str.replace(':', '', regex=False)
    )

    class Token:
        def __init__(self, kind, text, seq=None, id_=None, type_=None):
            self.kind = kind
            self.text = text
            self.seq = seq
            self.id_ = id_
            self.type_ = type_

        def visible_length(self):
            if self.kind == 'del':
                return 0
            if self.kind == 'add':
                return sum(
                    t.visible_length() if isinstance(t, Token) else len(t)
                    for t in self.text
                )
            if self.kind == 'text':
                return len(self.text)
            return len(self.text)

        def to_xml(self):
            if self.kind == 'text':
                return escape(self.text)
            inner = ""
            for t in self.text:
                if isinstance(t, Token):
                    inner += t.to_xml()
                else:
                    inner += escape(t)
            if self.kind == 'add':
                return (
                    '<add seq="' + str(self.seq) +
                    '" type="context" evidence="' + str(self.id_) +
                    '">' + inner + '</add>'
                )
            if self.kind == 'del':
                return (
                    '<del seq="' + str(self.seq) +
                    '" type="' + str(self.type_) +
                    '" evidence="' + str(self.id_) +
                    '">' + inner + '</del>'
                )
            return inner

    def visible_len(item):
        if isinstance(item, Token):
            return item.visible_length()
        return len(item)

    def sequence_visible_length(items):
        return sum(visible_len(item) for item in items)

    def compact_items(items):
        compacted = []
        for item in items:
            if item is None:
                continue
            if isinstance(item, str):
                if not item:
                    continue
                if compacted and isinstance(compacted[-1], str):
                    compacted[-1] += item
                else:
                    compacted.append(item)
                continue
            if isinstance(item, Token):
                if item.kind == 'add':
                    item.text = compact_items(item.text)
                    if not item.text:
                        continue
                elif item.kind == 'text':
                    if not item.text:
                        continue
                elif item.kind == 'del':
                    if not item.text:
                        continue
                compacted.append(item)
        return compacted

    def get_visible_index(tokens, pos):
        visible_pos = 0
        for i, token in enumerate(tokens):
            length = visible_len(token)
            if visible_pos + length > pos:
                return i, pos - visible_pos
            visible_pos += length
        return len(tokens), 0

    def insert_token(tokens, token, pos):
        idx, offset = get_visible_index(tokens, pos)
        if idx >= len(tokens):
            tokens.append(token)
            return
        target = tokens[idx]
        if isinstance(target, str):
            before = target[:offset]
            after = target[offset:]
            replacement = []
            if before:
                replacement.append(before)
            replacement.append(token)
            if after:
                replacement.append(after)
            tokens[idx:idx + 1] = replacement
            return
        if isinstance(target, Token):
            if target.kind == 'text':
                before = target.text[:offset]
                after = target.text[offset:]
                replacement = []
                if before:
                    replacement.append(Token('text', before))
                replacement.append(token)
                if after:
                    replacement.append(Token('text', after))
                tokens[idx:idx + 1] = replacement
                return
            if target.kind == 'add':
                insert_token(target.text, token, offset)
                return
        tokens.insert(idx, token)

    def delete_char(tokens, pos):
        if pos < 0:
            return None
        idx, offset = get_visible_index(tokens, pos)
        if idx >= len(tokens):
            return None
        target = tokens[idx]
        if isinstance(target, str):
            if offset < len(target):
                deleted_char = target[offset]
                before = target[:offset]
                after = target[offset + 1:]
                replacement = []
                if before:
                    replacement.append(before)
                if after:
                    replacement.append(after)
                tokens[idx:idx + 1] = replacement
                return deleted_char
        elif isinstance(target, Token):
            if target.kind == 'text':
                if offset < len(target.text):
                    deleted_char = target.text[offset]
                    target.text = target.text[:offset] + target.text[offset + 1:]
                    if not target.text:
                        tokens.pop(idx)
                    return deleted_char
            elif target.kind == 'add':
                deleted_char = delete_char(target.text, offset)
                target.text = compact_items(target.text)
                if not target.text:
                    tokens.pop(idx)
                return deleted_char
        return None

    def pop_last_visible_char(items):
        for i in range(len(items) - 1, -1, -1):
            item = items[i]
            if isinstance(item, Token) and item.kind == 'del':
                continue
            if isinstance(item, Token) and item.kind == 'add':
                deleted_char = pop_last_visible_char(item.text)
                if deleted_char is not None:
                    item.text = compact_items(item.text)
                    if not item.text:
                        items.pop(i)
                    return deleted_char
                continue
            if isinstance(item, str):
                if not item:
                    continue
                deleted_char = item[-1]
                if len(item) == 1:
                    items.pop(i)
                else:
                    items[i] = item[:-1]
                return deleted_char
        return None

    markup_tokens = []
    current_add = []
    current_add_pos = None
    current_add_seq = None
    current_add_id = None
    sentence_end_pending = False
    pending_flush_after_pre_context_del = False
    last_context_del = None
    last_context_del_end_pos = None

    def flush_current_add():
        nonlocal current_add, current_add_pos, current_add_seq, current_add_id
        if current_add:
            cleaned = compact_items(current_add.copy())
            if cleaned:
                new_token = Token(
                    'add',
                    cleaned,
                    seq=current_add_seq,
                    id_=current_add_id
                )
                insert_token(markup_tokens, new_token, current_add_pos)
        current_add = []
        current_add_pos = None
        current_add_seq = None
        current_add_id = None

    def handle_deletion(delete_pos, seq, id_, allow_pre_context=False):
        nonlocal pending_flush_after_pre_context_del, last_context_del, last_context_del_end_pos
        if delete_pos < 0:
            return
        current_visible_len = sequence_visible_length(current_add)
        if (
            allow_pre_context
            and current_add
            and current_add_pos is not None
            and current_visible_len > 0
            and delete_pos == current_add_pos + current_visible_len - 1
        ):
            deleted_char = pop_last_visible_char(current_add)
            if deleted_char is not None:
                last = current_add[-1] if current_add else None
                if (
                    isinstance(last, Token)
                    and last.kind == 'del'
                    and last.type_ == 'pre-context'
                ):
                    last.text.insert(0, deleted_char)
                else:
                    del_token = Token(
                        'del',
                        [deleted_char],
                        seq=seq,
                        id_=id_,
                        type_="pre-context"
                    )
                    current_add.append(del_token)
                pending_flush_after_pre_context_del = True
            last_context_del = None
            last_context_del_end_pos = None
            return
        if current_add:
            flush_current_add()
        pending_flush_after_pre_context_del = False
        if (
            last_context_del is not None
            and last_context_del_end_pos is not None
            and delete_pos == last_context_del_end_pos - 1
        ):
            deleted_char = delete_char(markup_tokens, delete_pos)
            if deleted_char is not None:
                last_context_del.text.insert(0, deleted_char)
                last_context_del_end_pos = delete_pos
            return
        deleted_char = delete_char(markup_tokens, delete_pos)
        if deleted_char is not None:
            del_token = Token(
                'del',
                [deleted_char],
                seq=seq,
                id_=id_,
                type_="context"
            )
            insert_token(markup_tokens, del_token, delete_pos)
            last_context_del = del_token
            last_context_del_end_pos = delete_pos

    for _, row in keyboard_df.iterrows():
        key = str(row['Input']).strip()
        pos = int(row.get('Caret_position', 0))
        seq = str(row.get('Start_clock', 0))
        id_ = int(row.get('Index', 0))

        if key == 'SPACE':
            char = ' '
        elif key == 'ENTER':
            char = '\n'
        elif key == 'BACK_SPACE':
            handle_deletion(pos, seq, id_, allow_pre_context=True)
            continue
        elif key in {'DELETE', 'DEL', 'FORWARD_DELETE'}:
            handle_deletion(pos, seq, id_)
            continue
        elif any(mod in key for mod in ['SHIFT', 'CTRL', 'ALT', 'LEFT', 'RIGHT', 'UP', 'DOWN', 'CAPS', 'UCAPS']):
            continue
        else:
            char = key

        last_context_del = None
        last_context_del_end_pos = None

        if pending_flush_after_pre_context_del:
            flush_current_add()
            pending_flush_after_pre_context_del = False
            current_add_pos = pos
            current_add_seq = seq
            current_add_id = id_
            current_add.append(char)
            if sentence_end_pending and char == ' ':
                flush_current_add()
                sentence_end_pending = False
            elif char in {'.', '!', '?', '\n'}:
                sentence_end_pending = True
            else:
                sentence_end_pending = False
            continue

        if current_add_pos is None or pos != current_add_pos + sequence_visible_length(current_add):
            flush_current_add()
            current_add_pos = pos
            current_add_seq = seq
            current_add_id = id_

        current_add.append(char)

        if sentence_end_pending and char == ' ':
            flush_current_add()
            sentence_end_pending = False
        elif char in {'.', '!', '?', '\n'}:
            sentence_end_pending = True
        else:
            sentence_end_pending = False

    flush_current_add()

    session_duration = df['End_clock'].iloc[-1]

    date_match = re.search(r'(\d{2}-\d{2}-\d{4})', first_row)
    date = date_match.group(1) if date_match else ""

    time_match = re.search(r'(\d{2}:\d{2}:\d{2})', first_row)
    time = time_match.group(1) if time_match else ""

    final_xml = ""
    for token in markup_tokens:
        if isinstance(token, Token):
            final_xml += token.to_xml()
        else:
            final_xml += escape(token)

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<TEI xmlns="http://www.tei-c.org/ns/1.0">',
        '    <teiHeader>',
        '        <fileDesc>',
        '            <titleStmt>',
        '                <title>' + escape(title) + '</title>',
        '                <author>' + escape(author) + '</author>',
        '            </titleStmt>',
        '            <publicationStmt>',
        '                <p corresp="session">' + escape(str(session)) + '</p>',
        '                <p corresp="version">' + escape(str(version)) + '</p>',
        '            </publicationStmt>',
        '            <sourceDesc>',
        '                <p>',
        '                    <l>' + escape(date) + '</l>',
        '                    <l>' + escape(time) + '</l>',
        '                    <l>' + escape(str(session_duration)) + '</l>',
        '                </p>',
        '            </sourceDesc>',
        '        </fileDesc>',
        '    </teiHeader>',
        '    <text>',
        '        <body>',
        '            <p source="keystrokes">' + final_xml + '</p>',
        '        </body>',
        '    </text>',
        '</TEI>',
    ]
    return chr(10).join(lines) + chr(10)