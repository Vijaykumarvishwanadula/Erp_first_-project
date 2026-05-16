from django import forms

from .models import ProjectionSubtask, ProjectionTask, WeeklyProjectionEntry


class LoginForm(forms.Form):
    email = forms.EmailField(
        widget=forms.EmailInput(
            attrs={
                'class': 'form-control',
                'placeholder': 'Enter your email',
            }
        )
    )
    password = forms.CharField(
        widget=forms.PasswordInput(
            attrs={
                'class': 'form-control',
                'placeholder': 'Enter your password',
            }
        )
    )


class WeeklyProjectionEntryForm(forms.ModelForm):
    class Meta:
        model = WeeklyProjectionEntry
        fields = ['day', 'domain', 'task', 'subtask', 'hours']
        labels = {
            'day': 'Week/Day',
            'hours': 'Number of Hours',
        }
        widgets = {
            'day': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'placeholder': 'Enter week/day',
                }
            ),
            'domain': forms.Select(attrs={'class': 'form-select', 'id': 'domainSelect'}),
            'task': forms.Select(attrs={'class': 'form-select', 'id': 'taskSelect'}),
            'subtask': forms.Select(attrs={'class': 'form-select', 'id': 'subtaskSelect'}),
            'hours': forms.NumberInput(
                attrs={
                    'class': 'form-control',
                    'min': '0',
                    'step': '0.25',
                    'placeholder': 'Enter hours',
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['task'].queryset = ProjectionTask.objects.none()
        self.fields['subtask'].queryset = ProjectionSubtask.objects.none()

        domain_id = self.data.get('domain') or self.initial.get('domain')
        task_id = self.data.get('task') or self.initial.get('task')

        if self.instance and self.instance.pk:
            domain_id = domain_id or self.instance.domain_id
            task_id = task_id or self.instance.task_id

        if domain_id:
            self.fields['task'].queryset = ProjectionTask.objects.filter(domain_id=domain_id).order_by('name')

        if task_id:
            self.fields['subtask'].queryset = ProjectionSubtask.objects.filter(task_id=task_id).order_by('name')

    def clean(self):
        cleaned_data = super().clean()
        day = cleaned_data.get('day')
        domain = cleaned_data.get('domain')
        task = cleaned_data.get('task')
        subtask = cleaned_data.get('subtask')
        hours = cleaned_data.get('hours')

        if day:
            cleaned_data['day'] = day.strip()

        if task and domain and task.domain_id != domain.id:
            self.add_error('task', 'Select a valid task for the selected domain.')

        if subtask and task and subtask.task_id != task.id:
            self.add_error('subtask', 'Select a valid subtask for the selected task.')

        if hours is not None and hours <= 0:
            self.add_error('hours', 'Number of hours must be greater than zero.')

        return cleaned_data
