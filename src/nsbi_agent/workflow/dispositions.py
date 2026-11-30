"""The submission contract for one pending checker review."""
from collections import Counter

from nsbi_agent.workflow.tools import _function


DECISIONS = ('accepted', 'repaired', 'deferred')


def top_level_topics(record):
    """Collect the top-level issues that require a review disposition."""
    return tuple(dict.fromkeys(group['topic'] for group in record.get('review_items') or []
                               if isinstance(group, dict) and isinstance(group.get('topic'), str) and group['topic']))


class ReviewFormatError(ValueError):
    """Report an invalid disposition submission with review feedback."""
    def __init__(self, feedback):
        """Initialize the error with the rejected submission context."""
        super().__init__(feedback['error'])
        self.feedback = feedback


class ReviewSubmission:
    """Keep unambiguous rows in this review until a complete submission succeeds."""

    def __init__(self, topics):
        """Initialize the submission contract for the required review topics."""
        self.topics = tuple(topics)
        self.rows = {}
        self.rejected = 0

    def finish_tool(self):
        """Build the finish-stage tool schema for the current review."""
        row = {
            'type': 'object', 'required': ['topic', 'disposition'],
            'properties': {
                'topic': {'type': 'string', 'enum': list(self.topics)},
                'disposition': {'type': 'string', 'enum': list(DECISIONS)},
                'reason': {'type': 'string'}, 'evidence': {'type': 'array', 'items': {'type': 'string'}},
            }, 'additionalProperties': False,
        }
        return _function('finish_stage', 'Submit one disposition per listed top-level topic.',
                         {'stage': {'type': 'string', 'enum': ['dispositions']},
                          'complete': {'type': 'boolean'}, 'summary': {'type': 'string'},
                          'dispositions': {'type': 'array', 'items': row}},
                         ['stage', 'complete', 'summary'])

    def collect(self, submission):
        """Validate submitted dispositions against the required topics."""
        rows = submission if isinstance(submission, list) else []
        issues = []
        if not rows:
            issues.append('Supply a nonempty array of disposition rows.')
        counts = Counter(row['topic'] for row in rows if isinstance(row, dict) and isinstance(row.get('topic'), str))
        unknown = sorted(counts.keys() - self.topics)
        duplicates = sorted(name for name, count in counts.items() if count > 1)
        if unknown:
            issues.append('Unlisted topics: ' + ', '.join(unknown) + '.')
        if duplicates:
            issues.append('Duplicate topics: ' + ', '.join(duplicates) + '. Submit one decision per topic.')
        for row in rows:
            topic = row.get('topic') if isinstance(row, dict) else None
            if not isinstance(topic, str):
                issues.append('Each row needs a topic from the list.')
            elif topic in self.topics:
                if counts[topic] != 1 or row.get('disposition') not in DECISIONS:
                    self.rows.pop(topic, None)
                    if row.get('disposition') not in DECISIONS:
                        issues.append(f'Choose an allowed disposition for {topic}.')
                else:
                    self.rows[topic] = row
        missing = [name for name in self.topics if name not in self.rows]
        if not (issues or missing):
            return [self.rows[name] for name in self.topics]

        self.rejected += 1
        if missing:
            issues.insert(0, 'Missing top-level topics: ' + ', '.join(missing) + '.')
        issues.append('Use the exact top-level names. Put findings for child checks in the parent reason.')
        retry = self.rejected == 1
        issues.append('Submit the missing rows or a corrected full list once in this review.'
                      if retry else 'The one format resubmission has been used.')
        raise ReviewFormatError({'error': ' '.join(issues), 'allowed_topics': list(self.topics),
                                 'missing_topics': missing, 'retained_topics': list(self.rows),
                                 'retry_available': retry})
