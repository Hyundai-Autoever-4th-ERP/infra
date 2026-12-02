// Trusted Jenkins controller startup hook. Keep raw console output out of descriptions.
import hudson.model.Result
import hudson.model.Run
import hudson.model.TaskListener
import hudson.model.listeners.RunListener
import jenkins.model.Jenkins
import org.jenkinsci.plugins.workflow.job.WorkflowRun

class ErpFailureSummary extends RunListener<WorkflowRun> {
    ErpFailureSummary() { super(WorkflowRun.class) }

    boolean tracks(WorkflowRun run) {
        def name = run.parent.fullName
        name ==~ /(?:erp-(?:auth|inventory|item|notification|procurement|sales)|infra)\/(?:develop|main)/ ||
            name in ['erp-dev-release', 'erp-sql-restart']
    }

    void annotate(WorkflowRun run) {
        if (!tracks(run) || run.result != Result.FAILURE) return
        def prefix = '실패 원인 · '
        if (run.description?.contains(prefix)) return
        def log = run.getLog(250).join('\n')
        def syntax = log =~ /(?:^|\/)(vars\/[\w.-]+\.groovy|Jenkinsfile(?:\.[\w-]+)?):\s*(\d+):\s*Expected a step/
        String reason
        if (syntax.find()) {
            reason = "파이프라인 문법 오류 · ${syntax.group(1)}:${syntax.group(2)} · Expected a step"
        } else if (log.contains('Auth login check requires')) {
            reason = '개발 배포 검증 · Auth 검증 계정 파일 누락'
        } else if (log.contains('Auth login response missing token') || log.contains('auth: login returned 401')) {
            reason = '개발 배포 검증 · 로그인 계정 또는 토큰 응답 확인'
        } else if (log.contains('Restart changed existing rows or seed data')) {
            reason = 'SQL 재기동 검사 · 재기동 전후 데이터 불일치'
        } else if (log.contains('There were failing tests')) {
            reason = 'Gradle 테스트 실패 · 콘솔의 실패한 테스트 확인'
        } else if (log.contains('CpsCompilationErrorsException')) {
            reason = '파이프라인 컴파일 실패 · 콘솔의 startup failed 확인'
        } else {
            reason = '콘솔에서 첫 오류 확인'
        }
        run.setDescription([run.description, prefix + reason].findAll { it }.join('\n'))
    }

    @Override void onCompleted(WorkflowRun run, TaskListener listener) {
        try { annotate(run) }
        catch (Exception ignored) { listener.logger.println('ERP 실패 요약을 기록하지 못했습니다.') }
    }
}

def listeners = Jenkins.get().getExtensionList(RunListener.class)
listeners.findAll { it.class.name == ErpFailureSummary.name }.each { listeners.remove(it) }
listeners.add(new ErpFailureSummary())
