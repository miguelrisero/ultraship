#!/usr/bin/env python3
"""Take thread IDs only from threads.sh output for the same PR; never build or guess one."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

LOOKUP = 'query($id:ID!){node(id:$id){__typename ... on PullRequestReviewThread{pullRequest{number repository{nameWithOwner}}}}}'
REPLY = 'mutation($id:ID!,$body:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$id,body:$body}){comment{url}}}'
RESOLVE = 'mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}'
COMMENTS = 'query($id:ID!,$after:String){node(id:$id){... on PullRequestReviewThread{comments(first:100,after:$after){pageInfo{hasNextPage endCursor}nodes{author{login}url body}}}}}'


def graphql(query, thread, body=None, after=None):
    arguments = ['gh', 'api', '--hostname', 'github.com', 'graphql', '-f', 'query=' + query, '-f', 'id=' + thread]
    if body is not None:
        arguments += ['-f', 'body=' + body]
    if after is not None:
        arguments += ['-f', 'after=' + after]
    result = subprocess.run(arguments, text=True, capture_output=True)
    if result.returncode:
        raise ValueError('GitHub request failed')
    response = json.loads(result.stdout)
    if not isinstance(response, dict) or 'errors' in response:
        raise ValueError('GitHub response has errors')
    return response['data']


def belongs_to_pr(url, repository, number):
    return isinstance(url, str) and re.match(
        r'https://github\.com/' + re.escape(repository) + r'/pull/' + str(number) + r'(?=$|[#/?])',
        url, re.IGNORECASE)


def read_comments(thread, repository, number):
    comments = []
    after = None
    cursors = set()
    while True:
        connection = graphql(COMMENTS, thread, after=after)['node']['comments']
        page = connection['pageInfo']
        nodes = connection['nodes']
        if type(page['hasNextPage']) is not bool or not isinstance(nodes, list):
            raise ValueError('invalid comments page')
        for comment in nodes:
            author = 'ghost' if comment['author'] is None else comment['author']['login']
            if not isinstance(author, str) or not author or not isinstance(comment['body'], str):
                raise ValueError('invalid comment')
            if not belongs_to_pr(comment['url'], repository, number):
                raise ValueError('comment URL does not belong to this PR')
            comments.append({'author': author, 'url': comment['url'], 'body': comment['body']})
        after = page['endCursor']
        if after is not None and (not isinstance(after, str) or not after):
            raise ValueError('invalid comments cursor')
        if not page['hasNextPage']:
            break
        if after is None or after in cursors:
            raise ValueError('invalid comments cursor')
        cursors.add(after)
    if not comments:
        raise ValueError('thread has no comments')
    return comments


MAX_REPLY_BYTES = 64 * 1024
REPLY_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
REPLY_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY


def read_reply_body(path):
    cwd = Path.cwd()
    for base, prefixes in (('.', ('.scratch/', './.scratch/', str(cwd / '.scratch') + '/')),
                           ('..', ('../.scratch/', str(cwd.parent / '.scratch') + '/'))):
        prefix = next((prefix for prefix in prefixes if path.startswith(prefix)), None)
        if prefix:
            break
    else:
        raise ValueError('expected a reply draft in .scratch in the current directory or its parent')
    parts = path[len(prefix):].split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError('invalid reply draft path')

    try:
        directory = os.open(base, REPLY_DIRECTORY_FLAGS)
        try:
            for part in ('.scratch', *parts[:-1]):
                child = os.open(part, REPLY_DIRECTORY_FLAGS, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(parts[-1], REPLY_FILE_FLAGS, dir_fd=directory)
        finally:
            os.close(directory)

        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise ValueError('expected a regular reply draft owned by the current user with one link')
            if info.st_size > MAX_REPLY_BYTES:
                raise ValueError('reply draft exceeds 64 KiB')
            with os.fdopen(fd, 'rb', closefd=False) as draft:
                data = draft.read(MAX_REPLY_BYTES + 1)
        finally:
            os.close(fd)
        if len(data) > MAX_REPLY_BYTES:
            raise ValueError('reply draft exceeds 64 KiB')
        return data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
    except (OSError, UnicodeDecodeError):
        raise ValueError('cannot open or read the UTF-8 reply draft') from None


def main(arguments):
    try:
        if not arguments or arguments[0] not in ('reply', 'resolve', 'read'):
            raise ValueError('usage: thread_reply.py reply <PR URL> <thread ID> <body file> | resolve <PR URL> <thread ID> | read <PR URL> <thread ID>')
        action = arguments[0]
        if len(arguments) != (4 if action == 'reply' else 3):
            raise ValueError('wrong number of arguments')
        pr, thread = arguments[1:3]
        match = re.fullmatch(r'https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)', pr)
        if not match:
            raise ValueError('invalid PR URL')
        if not re.fullmatch(r'PRRT_[A-Za-z0-9_-]+', thread):
            raise ValueError('invalid thread ID')
        body = read_reply_body(arguments[3]) if action == 'reply' else None
        if body is not None and not body.strip():
            raise ValueError('empty reply body')
        repository = match[1] + '/' + match[2]
        number = int(match[3])
        node = graphql(LOOKUP, thread)['node']
        if node['__typename'] != 'PullRequestReviewThread':
            raise ValueError('node is not a review thread')
        pull = node['pullRequest']
        if (pull['repository']['nameWithOwner'].casefold() != repository.casefold()
                or type(pull['number']) is not int or pull['number'] != number):
            raise ValueError('thread belongs to another repository or PR')
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print('refused: ' + str(error), file=sys.stderr)
        return 2
    try:
        if action == 'read':
            comments = read_comments(thread, repository, number)
            print(json.dumps({'thread': thread, 'comments': comments}, ensure_ascii=False))
            return 0
        response = graphql(REPLY if action == 'reply' else RESOLVE, thread, body)
        if action == 'reply':
            url = response['addPullRequestReviewThreadReply']['comment']['url']
            if not belongs_to_pr(url, repository, number):
                raise ValueError('reply URL does not belong to this PR')
            print(url)
        else:
            if response['resolveReviewThread']['thread']['isResolved'] is not True:
                raise ValueError('thread remains unresolved')
            print('resolved ' + thread)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print('failed: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
