// Run in the controller Script Console after installing github-scm-trait-notification-context.
import hudson.util.XStream2
import jenkins.branch.Branch
import jenkins.model.Jenkins
import jenkins.scm.api.SCMSource
import jenkins.scm.impl.trait.WildcardSCMHeadFilterTrait
import org.jenkinsci.plugins.github_branch_source.GitHubSCMSource
import org.jenkinsci.plugins.githubScmTraitNotificationContext.NotificationContextTrait

def controller = Jenkins.get()
def branches = ['main', 'develop']
def copy = new XStream2()
copy.setClassLoader(controller.pluginManager.uberClassLoader)
// Jenkins assigns each branch source a permanent ID; keep the main source's existing ID.
copy.omitField(SCMSource, 'id')

for (domain in ['auth', 'inventory', 'item', 'notification', 'procurement', 'sales']) {
    def project = controller.getItem("erp-${domain}")
    assert project && !project.indexing?.building && !project.items.any { it.building } : "Busy or missing: erp-${domain}"
    def sources = project.sources
    assert sources.every {
        it.source instanceof GitHubSCMSource && it.source.repoOwner == 'Hyundai-Autoever-4th-ERP' &&
            it.source.repository == project.name
    }
    if (sources.size() == 1) {
        def original = sources.first()
        def filters = original.source.traits.findAll { it instanceof WildcardSCMHeadFilterTrait }
        assert filters.size() == 1 && !filters[0].excludes && filters[0].includes.tokenize().toSet() == branches.toSet()
        assert !original.source.traits.any { it instanceof NotificationContextTrait }
        def sourceXml = copy.toXML(original)
        def separated = branches.collect { branch ->
            def entry = copy.fromXML(sourceXml)
            entry.source.setId(branch == 'main' ? original.source.id : "${original.source.id}-develop")
            entry.source.traits = entry.source.traits.findAll { !(it instanceof WildcardSCMHeadFilterTrait) } + [
                new WildcardSCMHeadFilterTrait(branch, ''),
                new NotificationContextTrait("jenkins/${branch}", false)
            ]
            entry
        }
        project.setSourcesList(separated)
        project.save()
        sources = project.sources
    }
    assert sources.size() == branches.size()
    branches.each { branch ->
        def matches = sources.findAll { entry ->
            entry.source.traits.any { it instanceof WildcardSCMHeadFilterTrait && it.includes == branch && !it.excludes }
        }
        assert matches.size() == 1
        def source = matches[0].source
        def context = source.traits.findAll { it instanceof NotificationContextTrait }
        assert context.size() == 1 && context[0].contextLabel == "jenkins/${branch}" && !context[0].typeSuffix
        def job = project.getItem(branch)
        if (job) {
            def factory = project.projectFactory
            def previous = factory.getBranch(job)
            if (previous.sourceId != source.id) {
                def updated = new Branch(source.id, previous.head, previous.scm, previous.properties)
                updated.setActions(previous.actions)
                factory.setBranch(job, updated)
                job.save()
            }
            assert SCMSource.SourceByItem.findSource(job)?.id == source.id
        }
        println "${project.name}/${branch} -> jenkins/${branch}"
    }
}
