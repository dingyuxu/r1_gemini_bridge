---
trigger: always_on
---

# Git 提交策略

- **不要自动 `git commit`。** 完成代码改动并验证后停下来，把改动摘要交给用户 review。
- 只有在用户 review 完 diff 并**明确要求**（如"commit 一下"、"提交"）时才执行 `git commit`。
- 同样不要自动执行 `git push`、`git commit --amend`、`git reset`、`git rebase` 等改写历史或推送远端的操作，除非用户明确要求。
- `git add` 可以在用户要求 commit 时一并执行；不要提前 stage 以免干扰用户查看 `git diff`。
- 每轮改动结束时，用一句话提醒用户当前有未提交的改动即可，不要反复催促。
